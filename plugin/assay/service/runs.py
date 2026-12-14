from __future__ import annotations

import hashlib
import json
import mimetypes
import os
import re
import shutil
import tempfile
from pathlib import Path
from uuid import UUID

from psycopg.types.json import Jsonb

from assay import paths
from assay.errors import Invalid, NotApproved, NotFound
from assay.html_redact import redact_html
from assay.models import Evidence, Run, RunStep
from assay.secrets import known_values, scrub
from assay.service.base import ServiceBase
from assay.service.credentials import ALIAS_RE
from assay.service.flags import flag_state_at
from assay.service.knowledge import REV_SELECT
from assay.storage import blobs

MAX_EVIDENCE_BYTES = 200 * 1024 * 1024  # room for a video of a long run
mimetypes.add_type("video/webm", ".webm")
mimetypes.add_type("application/zip", ".zip")
VERDICTS = ("pass", "fail", "blocked", "data_issue")
TRIAL_VERDICTS = ("runnable", "mismatch", "not_runnable", "data_issue")
STEP_STATUSES = ("passed", "assertion_failed", "mismatch", "error", "blocked", "skipped", "not_run",
                 "missing_prerequisite", "data_issue")
FAILING = ("assertion_failed", "mismatch", "error", "blocked", "missing_prerequisite")
RUN_KINDS = ("official", "trial")
METHODS = ("agent_browser", "manual")
EVIDENCE_KINDS = ("screenshot", "page_html", "a11y", "network", "video", "console")

RUN_SELECT = """select r.*, t.key as test_key, v.version as test_version, u.name as author, p.key as project_key,
                       t.project_id, v.title as test_title, v.steps as test_steps, ex.key as execution_key
                from runs r join test_versions v on v.id = r.test_version_id join tests t on t.id = v.test_id
                join projects p on p.id = t.project_id join users u on u.id = r.author_id
                left join execution_items ei on ei.id = r.execution_item_id
                left join executions ex on ex.id = ei.execution_id"""


def _norm(text) -> str:
    return " ".join((text or "").split()).lower()


def _drop_ignored_lines(text: str, ignore) -> str:
    """Console lines containing any `evidence.console_ignore` substring are removed; the count is noted at the end."""
    needles = [s for s in (ignore or ()) if isinstance(s, str) and s]
    if not needles:
        return text
    lines = text.splitlines(keepends=True)
    kept = [ln for ln in lines if not any(n in ln for n in needles)]
    dropped = len(lines) - len(kept)
    if not dropped:
        return text
    body = "".join(kept)
    if body and not body.endswith("\n"):
        body += "\n"
    return f"{body}({dropped} line(s) ignored by evidence.console_ignore)\n"


def _prepare_evidence_bytes(path: Path, kind, media, console_ignore=()) -> bytes | None:
    """Content to store instead of the file (page HTML reduction, scrubbing), or None to copy the file as is."""
    if kind == "page_html":
        if path.suffix.lower() not in (".html", ".htm"):
            raise Invalid("page HTML evidence must be a .html or .htm file")
        try:
            text = path.read_bytes().decode("utf-8")
        except UnicodeDecodeError:
            raise Invalid("page HTML is not UTF-8 text") from None
        if text.lstrip().startswith('"'):  # the MCP browser_evaluate filename output: a JSON string
            try:
                decoded = json.loads(text.strip())
            except ValueError:
                raise Invalid("page HTML starts with a quote but is not a JSON string") from None
            if isinstance(decoded, str):
                text = decoded
        return scrub(redact_html(text)).encode("utf-8")
    if kind in ("a11y", "network", "console") or media.startswith("text/") or media == "application/json":
        text = path.read_bytes().decode("utf-8", errors="replace")
        if kind == "console":
            text = _drop_ignored_lines(text, console_ignore)
        return scrub(text).encode("utf-8")
    return None


def page_html_paths(conn) -> set[str]:
    """Stored paths of page HTML evidence: Assay keeps these; they are never attached to tracker issues."""
    return {r["path"] for r in conn.execute(
        "select path from evidence where kind = 'page_html' or (kind is null and media_type = 'text/html')")}


class RunsMixin(ServiceBase):
    def _run(self, conn, r) -> Run:
        return self._runs(conn, [r])[0]

    def _runs(self, conn, rows) -> list[Run]:
        """Runs for `rows` in a fixed number of queries: evidence, run steps, version steps, version knowledge."""
        if not rows:
            return []
        run_ids = [r["id"] for r in rows]
        vids = list({r["test_version_id"] for r in rows})
        evidence: dict = {}
        for e in conn.execute("select * from evidence where run_id = any(%s) order by created_at, ctid", (run_ids,)):
            evidence.setdefault(e["run_id"], []).append(
                Evidence(e["id"], e["run_id"], e["label"], e["sha256"], e["size_bytes"], e["media_type"], e["path"],
                         e["step"], e["kind"], e["attached_after_run"], e["project_id"], e["agent_run_id"]))
        step_rows: dict = {}
        for x in conn.execute("select * from run_steps where run_id = any(%s) order by step", (run_ids,)):
            step_rows.setdefault(x["run_id"], []).append(x)
        vsteps = {v["id"]: list(v["steps"]) for v in
                  conn.execute("select id, steps from test_versions where id = any(%s)", (vids,))}
        kids: dict = {}
        for k in conn.execute("""select test_version_id, knowledge_revision_id from test_version_knowledge
                                 where test_version_id = any(%s) order by ctid""", (vids,)):
            kids.setdefault(k["test_version_id"], []).append(str(k["knowledge_revision_id"]))
        planned = self._runs_planned(conn, rows, kids)
        out = []
        for r in rows:
            vs_all = vsteps.get(r["test_version_id"], [])
            steps = []
            for x in step_rows.get(r["id"], []):
                vs = vs_all[x["step"] - 1] if x["step"] <= len(vs_all) else {}
                rule = ({"basis": "rule", "citation": vs.get("citation"),
                         "knowledge_revision_ids": list(kids.get(r["test_version_id"], []))}
                        if vs.get("basis", "rule") in ("rule", "imported") else {"basis": "observed"})
                if rule["basis"] == "rule" and planned.get(r["id"]):
                    rule["planned"] = planned[r["id"]]
                steps.append(RunStep(x["step"], x["status"], x["action"], x["expected"], x["actual"], x["reason"],
                                     x["credential_alias"], rule, x["data_note"], x.get("app")))
            failing = [x for x in steps if x.status in FAILING]
            summary = None
            if failing:
                parts = [f"step {x.step} " + (f"missing credential `{x.credential_alias}`"
                                              if x.status == "missing_prerequisite" and x.credential_alias
                                              else x.status.replace("_", " ")) for x in failing]
                summary = f"{len(failing)} of {len(vs_all)} steps failed: " + ", ".join(parts)
            elif r["verdict"] not in (None, "pass", "runnable"):
                word = {"fail": "failed", "blocked": "blocked", "mismatch": "mismatch",
                        "not_runnable": "not runnable", "data_issue": "data issue"}.get(
                            r["verdict"], str(r["verdict"]).replace("_", " "))
                obs = list(r["observations"] or [])
                if obs:
                    summary = f"{word} with {len(obs)} observation(s): " + "; ".join(obs)
                elif (r["actual"] or "").strip():
                    summary = f"{word}: " + r["actual"].strip()[:120]
                else:
                    summary = word
            out.append(Run(r["id"], r["test_key"], r["test_version"], r["environment"], r["method"], r["driver"],
                           r["status"], r["actual"], r["verdict"], list(r["observations"]), evidence.get(r["id"], []),
                           r["author"], r["created_at"], r["finished_at"], r["kind"], r["execution_key"], steps,
                           summary, r["voided_at"], r["void_reason"], r["replaced_by"], r["video"],
                           r["video_reason"], r.get("apps")))
        return out

    def _runs_planned(self, conn, rows, kids) -> dict:
        """{run id: [{item_id, version, flag, applies}]}: the approved planned revisions behind a flag for the items
        the run's test version cites, and whether each applies in the run's environment. `applies` is true when the
        run is in the planned story's session or the flag is `on` there, "partial" when it is partial (both variants
        are possible: the executor records which one it saw), else false. Which revisions the test cites is unchanged."""
        cited = {k for r in rows for k in kids.get(r["test_version_id"], [])}
        if not cited:
            return {}
        items = {r["id"]: r["item_id"] for r in conn.execute(
            "select id, item_id from knowledge_revisions where id = any(%s)", (list(cited),))}
        plans: dict = {}
        for p in conn.execute(REV_SELECT + " where r.item_id = any(%s) and r.pending and r.status = 'confirmed'"
                              " and r.planned_flag is not null and r.planned_for is not null"
                              " and not exists (select 1 from knowledge_revisions n where n.supersedes = r.id)"
                              " order by r.item_id, r.version", (list(set(items.values())),)).fetchall():
            cur = conn.execute("select * from knowledge_current where item_id = %s", (p["item_id"],)).fetchone()
            if cur is not None and not self._is_stale(conn, p, cur):
                plans.setdefault(p["item_id"], []).append(p)
        if not plans:
            return {}
        stories: dict = {}
        for r in rows:
            if r.get("session_id") and r["session_id"] not in stories:
                s = conn.execute("select subject_ref, story_key from sessions where id = %s", (r["session_id"],)).fetchone()
                stories[r["session_id"]] = {s["subject_ref"], s["story_key"]} - {None} if s else set()
        out: dict = {}
        for r in rows:
            seen, entries = set(), []
            for rev in kids.get(r["test_version_id"], []):
                for p in plans.get(items.get(UUID(rev)), []):
                    if p["id"] in seen:
                        continue
                    seen.add(p["id"])
                    state = flag_state_at(conn, r.get("project_id"), p["planned_flag"], r["environment"],
                                          r["created_at"])
                    if p["planned_for"] in stories.get(r.get("session_id"), ()) or state == "on":
                        applies = True
                    else:
                        applies = "partial" if state == "partial" else False
                    entries.append({"item_id": str(p["item_id"]), "version": p["version"], "flag": p["planned_flag"],
                                    "applies": applies})
            if entries:
                out[r["id"]] = entries
        return out

    def _version_steps(self, conn, r) -> list[dict]:
        row = conn.execute("select steps from test_versions where id = %s", (r["test_version_id"],)).fetchone()
        return list(row["steps"])

    def record_step(self, run_id, step: int, status: str, actual: str = "", reason: str = "",
                    expected: str | None = None, credential_alias: str | None = None,
                    data_note: str | None = None) -> RunStep:
        if status not in STEP_STATUSES:
            raise Invalid(f"step status must be one of {list(STEP_STATUSES)}")
        if credential_alias and not ALIAS_RE.match(credential_alias):
            raise Invalid("a credential alias is letters, digits, '_' or '-' (no '.'), up to 64 characters")
        if credential_alias and status != "missing_prerequisite":
            raise Invalid("a credential belongs only to a missing_prerequisite step")
        reason = (reason or "").strip()
        if status == "missing_prerequisite" and credential_alias and not reason:
            reason = f"needs credential `{credential_alias}` on this machine"
        if (status in FAILING or status == "data_issue") and not reason:
            raise Invalid(f"a {status} step needs a reason")
        if status in ("assertion_failed", "mismatch") and not (actual or "").strip():
            raise Invalid(f"a {status} step needs the actual result")
        known = known_values()
        actual, reason = scrub(actual or "", known), scrub(reason, known)
        data_note = scrub(data_note.strip(), known) if data_note and data_note.strip() else None
        expected = scrub(expected, known) if expected is not None else None
        with self.db.connect() as conn:
            run = self._run_row(conn, run_id, lock=True)
            if run["status"] != "running":
                raise Invalid(f"run {run['id']} is finished; steps can only be recorded while it runs")
            vsteps = self._version_steps(conn, run)
            if isinstance(step, bool) or not isinstance(step, int) or not 1 <= step <= len(vsteps):
                raise Invalid(f"step must be between 1 and {len(vsteps)}")
            vs = vsteps[step - 1]
            if run["method"] == "agent_browser":
                self._check_video_state(conn, run)
                if status == "passed":
                    self._check_proof(conn, run, step, actual, vs["expected"] if expected is None else expected)
            conn.execute("""insert into run_steps (run_id, step, status, action, expected, actual, reason, credential_alias, data_note, app)
                            values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                            on conflict (run_id, step) do update set status = excluded.status, action = excluded.action,
                              expected = excluded.expected, actual = excluded.actual, reason = excluded.reason,
                              credential_alias = excluded.credential_alias, data_note = excluded.data_note,
                              recorded_at = now()""",
                         (run["id"], step, status, vs["action"], vs["expected"] if expected is None else expected,
                          actual or "", reason, credential_alias, data_note, vs.get("app")))
            return next(x for x in self._run(conn, run).steps if x.step == step)

    def run_evidence_settings(self, run_id) -> dict:
        """The project's `evidence` settings for this run (`steps`: light|full, `network`: full|off, `video`, …)."""
        with self.db.connect() as conn:
            run = self._run_row(conn, run_id)
            settings = conn.execute("select settings from projects where id = %s",
                                    (run["project_id"],)).fetchone()["settings"]
        return dict((settings or {}).get("evidence") or {})

    def _check_video_state(self, conn, run) -> None:
        settings = conn.execute("select settings from projects where id = %s", (run["project_id"],)).fetchone()["settings"]
        mode = ((settings or {}).get("evidence") or {}).get("video", "failures")
        if mode != "off" and not run["video"]:
            raise Invalid(f"start the video before step 1 (evidence.video is {mode}): assay run video {run['id']} "
                          f"started, or assay run video {run['id']} unavailable --reason \"…\"")

    def _check_proof(self, conn, run, step: int, actual: str, expected: str) -> None:
        """A passed agent step needs an actual that says what was seen and evidence attached since the run's previous
        record of another step (both times are database now())."""
        if not _norm(actual) or _norm(actual) == _norm(expected):
            raise Invalid("a passed step needs --actual describing what you saw, not the expected text")
        prev = conn.execute("""select coalesce(max(recorded_at), (select created_at from runs where id = %s)) as t
                               from run_steps where run_id = %s and step <> %s""",
                            (run["id"], run["id"], step)).fetchone()["t"]
        seen = conn.execute("""select 1 from evidence where run_id = %s and step = %s and created_at > %s
                               and kind in ('screenshot','a11y','page_html') limit 1""",
                            (run["id"], step, prev)).fetchone()
        if not seen:
            raise Invalid(f"step {step} cannot pass without evidence seen at this step: attach a screenshot first "
                          f"(assay run evidence {run['id']} <file> --step {step} --kind screenshot)")

    def set_run_video(self, run_id, state: str, reason: str = "") -> Run:
        if state not in ("started", "unavailable"):
            raise Invalid("video state must be started or unavailable")
        reason = scrub((reason or "").strip(), known_values())
        if state == "unavailable" and not reason:
            raise Invalid("video unavailable needs --reason: why no video can be recorded")
        with self.db.connect() as conn:
            run = self._run_row(conn, run_id, lock=True)
            if run["status"] != "running":
                raise Invalid(f"run {run['id']} is finished; the video state can only be set while it runs")
            conn.execute("update runs set video = %s, video_reason = %s where id = %s",
                         (state, reason or None, run["id"]))
            return self._run(conn, self._run_row(conn, run["id"]))

    def _run_row(self, conn, run_id, lock=False):
        rid = self._uuid(run_id, "run id")
        if lock:
            conn.execute("select 1 from runs where id = %s for update", (rid,))
        row = conn.execute(RUN_SELECT + " where r.id = %s", (rid,)).fetchone()
        if not row:
            raise NotFound(f"run {rid} does not exist")
        return row

    def start_run(self, test_key: str, version: int, environment: str, method: str = "agent_browser",
                  driver: str | None = None, kind: str = "official", execution: str | None = None,
                  trial_round: str | None = None, agent_run_id=None, apps: dict | None = None) -> Run:
        """An official run belongs to an item of `execution` (gate approved on that key); without one it gets a
        one-item execution of its own, finished with the run. Trial runs stay outside executions."""
        if kind not in RUN_KINDS:
            raise Invalid(f"run kind must be one of {list(RUN_KINDS)}")
        if kind == "trial" and execution:
            raise Invalid("trial runs stay outside executions; drop --execution or --trial")
        if trial_round and kind != "trial":
            raise Invalid("only trial runs belong to a trial round")
        if method not in METHODS:
            raise Invalid(f"method must be one of {list(METHODS)}")
        if driver not in (None, "mcp", "cli"):
            raise Invalid("driver must be mcp or cli")
        if not environment:
            raise Invalid("a run needs an environment")
        with self.db.connect() as conn:
            tr = self._resolve_key(conn, "test", test_key, missing=f"test {test_key} has no version {version}")
            test_key = tr["key"]  # an old key resolved through an alias
            v = conn.execute("""select v.id, v.test_id, v.status, t.origin, p.id as project_id,
                                       p.key as project_key
                                from test_versions v join tests t on t.id = v.test_id join projects p on p.id = t.project_id
                                where t.id = %s and v.version = %s""", (tr["id"], version)).fetchone()
            if not v:
                raise NotFound(f"test {test_key} has no version {version}")
            if kind == "trial":
                if v["status"] == "approved":
                    raise Invalid(f"{test_key} v{version} is approved; approved versions run officially")
                if v["status"] != "draft":
                    raise Invalid(f"{test_key} v{version} is {v['status']}; only drafts get trial runs")
            elif v["status"] != "approved":
                raise NotApproved(f"{test_key} v{version} is {v['status']}; only approved versions can be run")
            if kind == "trial" or v["origin"] == "exploration":
                env = self.environment_info(v["project_key"], environment)
                if env["exploration"] == "forbidden":
                    raise NotApproved(f"environment {environment} is not open to exploration; tests that came from "
                                      "exploration and trial runs need an environment marked allowed or disposable")
            round_id = self._round_for_run(conn, trial_round, test_key, environment) if trial_round else None
            item_id = None
            if execution:
                item_id = self._execution_item_for_run(conn, execution, test_key, version, environment)
            elif kind == "official":
                eid, _ = self._new_execution(conn, {"id": v["project_id"], "key": v["project_key"]},
                                             f"Run of {test_key}", environment, standalone=True)
                item_id = conn.execute("""insert into execution_items (execution_id, test_id, test_version_id, position)
                                          values (%s,%s,%s,1) returning id""",
                                       (eid, v["test_id"], v["id"])).fetchone()["id"]
            run_ref, session_id = self._provenance(conn, v["project_id"], agent_run_id)
            rid = conn.execute("""insert into runs (test_version_id, environment, method, driver, author_id, kind,
                                                    execution_item_id, trial_round_id, session_id, agent_run_id, apps)
                                  values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) returning id""",
                               (v["id"], environment, method, driver, self.actor.id, kind, item_id,
                                round_id, session_id, run_ref, Jsonb(apps) if apps else None)).fetchone()["id"]
            return self._run(conn, self._run_row(conn, rid))

    def _execution_item_for_run(self, conn, execution: str, test_key: str, version: int, environment: str):
        # `for share`: runs may start side by side, but the execution cannot be finished meanwhile.
        found = self._resolve_key(conn, "execution", execution, missing=f"execution {execution} does not exist")
        e = conn.execute("select id, key, status, environment, standalone from executions where id = %s for share",
                         (found["id"],)).fetchone()
        execution = e["key"]  # an old key resolved through an alias
        if e["standalone"]:
            raise Invalid(f"{execution} belongs to a single run; start an execution with assay execution start")
        if e["status"] != "open":
            raise Invalid(f"execution {execution} is {e['status']}; runs are added only while it is open")
        if environment != e["environment"]:
            raise Invalid(f"execution {execution} runs on {e['environment']}; a run on {environment} does not belong "
                          "to it")
        try:
            gates = self.gate_status(execution)
        except NotFound:
            gates = {}
        if "execution" not in gates:
            raise NotApproved(f"execution {execution} is not approved to run; the user approves it with: "
                              f"assay gate approve {execution} execution")
        item = conn.execute("""select i.id, v.version from execution_items i join tests t on t.id = i.test_id
                               join test_versions v on v.id = i.test_version_id
                               where i.execution_id = %s and t.key = %s and t.project_id = %s""",
                            (e["id"], test_key, found["project_id"])).fetchone()
        if not item:
            raise Invalid(f"{test_key} is not an item of execution {execution}")
        if item["version"] != version:
            raise Invalid(f"execution {execution} pinned {test_key} v{item['version']}; run that version, not v{version}")
        return item["id"]

    def page_html_paths(self) -> set[str]:
        with self.db.connect() as conn:
            return page_html_paths(conn)

    def _evidence_meta(self, file: Path, kind: str | None) -> tuple[Path, str | None, str, int]:
        """Validate an evidence file; returns (file, kind inferred from its type, media type, size)."""
        file = Path(file)
        if not file.is_file():
            raise Invalid(f"evidence file not found: {file}")
        real = file.resolve()
        secrets_file = paths.secrets_file().resolve()
        state_dir = (paths.home() / "state").resolve()
        if real == secrets_file or state_dir in real.parents:
            raise Invalid(f"{file} is Assay's own state or secrets file; it is never attached as evidence")
        if kind is not None and kind not in EVIDENCE_KINDS:
            raise Invalid(f"evidence kind must be one of {list(EVIDENCE_KINDS)}, not `{kind}`")
        media = mimetypes.guess_type(file.name)[0] or "application/octet-stream"
        if kind is None:
            kind = ("screenshot" if media.startswith("image/") else "video" if media.startswith("video/")
                    else "page_html" if media == "text/html" else None)
        size = file.stat().st_size
        if size > MAX_EVIDENCE_BYTES:
            raise Invalid(f"evidence file is {size} bytes; the limit is {MAX_EVIDENCE_BYTES}")
        return file, kind, media, size

    def _stage_evidence(self, conn, project_id, file: Path, kind, media, size) -> tuple[str, int, Path]:
        """Console filter (project settings), HTML redaction and scrubbing, then the cache and the blob store."""
        ignore = ()
        if kind == "console":
            settings = conn.execute("select settings from projects where id = %s", (project_id,)).fetchone()["settings"]
            ignore = ((settings or {}).get("evidence") or {}).get("console_ignore") or ()
        data = _prepare_evidence_bytes(file, kind, media, ignore)
        return self._store_evidence(conn, file, data, size)

    def add_evidence(self, run_id, file: Path, label: str, step: int | None = None, kind: str | None = None,
                     *, after_run: bool = False) -> Evidence:
        file, kind, media, size = self._evidence_meta(file, kind)
        with self.db.connect() as conn:
            run = self._run_row(conn, run_id, lock=True)
            if run["status"] != "running" and not after_run:
                raise Invalid(f"run {run['id']} is finished; evidence can only be added while it runs")
            if step is not None:
                count = len(self._version_steps(conn, run))
                if not 1 <= step <= count:
                    raise Invalid(f"step {step} does not exist; this run's version has {count} step(s)")
            sha, size, dest = self._stage_evidence(conn, run["project_id"], file, kind, media, size)
            row = conn.execute("""insert into evidence (run_id, project_id, label, sha256, path, size_bytes, media_type, step,
                                                        kind, attached_after_run)
                                  values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) returning *""",
                               (run["id"], run["project_id"], scrub(label, known_values()), sha, str(dest), size, media, step, kind,
                                after_run)).fetchone()
        return Evidence(row["id"], row["run_id"], row["label"], sha, size, media, str(dest), step, kind, after_run,
                        row["project_id"], row["agent_run_id"])

    def add_loose_evidence(self, project: str, file: Path, label: str, kind: str | None = None,
                           agent_run_id=None) -> Evidence:
        """Evidence that belongs to no run (an explorer screenshot); link it with `question open --evidence` or refs."""
        file, kind, media, size = self._evidence_meta(file, kind)
        masked = None
        if kind in ("a11y", "network", "console") or media.startswith("text/") or media == "application/json":
            # Text an explorer saved (console lines, a request list) may show the app's own tokens, which the known
            # secrets do not cover: mask the secret shapes before the bytes are stored.
            import tempfile

            from assay.service.anomalies import redact_anomaly_text

            text = redact_anomaly_text(file.read_bytes().decode("utf-8", errors="replace"))
            with tempfile.NamedTemporaryFile("w", suffix=file.suffix, delete=False, encoding="utf-8") as tmp:
                tmp.write(text)
            masked = Path(tmp.name)
            file, kind, media, size = self._evidence_meta(masked, kind)
        try:
            return self._add_loose_evidence(project, file, label, kind, media, size, agent_run_id)
        finally:
            if masked:
                masked.unlink(missing_ok=True)

    def evidence_label(self, evidence_id) -> str:
        with self.db.connect() as conn:
            row = conn.execute("select label from evidence where id = %s",
                               (self._uuid(evidence_id, "evidence id"),)).fetchone()
        if not row:
            raise NotFound(f"evidence {evidence_id} does not exist")
        return row["label"]

    def _add_loose_evidence(self, project, file, label, kind, media, size, agent_run_id) -> Evidence:
        with self.db.connect() as conn:
            pid = self._project_row(conn, project)["id"]
            arid, _ = self._provenance(conn, pid, agent_run_id)
            sha, size, dest = self._stage_evidence(conn, pid, file, kind, media, size)
            row = conn.execute("""insert into evidence (run_id, project_id, agent_run_id, label, sha256, path, size_bytes,
                                                        media_type, kind)
                                  values (NULL,%s,%s,%s,%s,%s,%s,%s,%s) returning *""",
                               (pid, arid, scrub(label, known_values()), sha, str(dest), size, media, kind)).fetchone()
        return Evidence(row["id"], None, row["label"], sha, size, media, str(dest), None, kind, False,
                        row["project_id"], row["agent_run_id"])

    def sync_evidence(self, project: str | None = None) -> dict:
        """Copy evidence bytes that exist only in the disk cache into the database, one commit per blob. Rows whose
        bytes are in neither place are listed as missing."""
        copied = already = 0
        missing: list[dict] = []
        with self.db.connect() as conn:
            sql = "select e.id, e.sha256, e.path from evidence e"
            params: tuple = ()
            if project:
                pid = self._project_row(conn, project)["id"]
                sql += " where e.project_id = %s"
                params = (pid,)
            rows = conn.execute(sql + " order by e.created_at, e.id", params).fetchall()
        by_sha: dict[str, list] = {}
        for r in rows:
            by_sha.setdefault(r["sha256"], []).append(r)
        for sha, group in by_sha.items():
            reason = None
            try:
                src = blobs.cache_path(sha)
            except NotFound:
                missing += [{"evidence_id": str(r["id"]), "sha256": sha, "path": r["path"],
                             "reason": "invalid sha256"} for r in group]
                continue
            try:
                with self.db.connect() as conn:  # an exception here rolls this blob's chunks back
                    if blobs.has(conn, sha):
                        already += 1
                        continue
                    if src.is_file():
                        blobs.put(conn, sha, src)
                        copied += 1
                        continue
            except Invalid:
                reason = "corrupt cache file"
            missing += [{"evidence_id": str(r["id"]), "sha256": sha, "path": r["path"],
                         **({"reason": reason} if reason else {})} for r in group]
        return {"copied": copied, "already": already, "missing": missing}

    def _store_evidence(self, conn, file: Path, data: bytes | None, size: int) -> tuple[str, int, Path]:
        """Hash the prepared bytes (or the file), write the disk cache and store the blob in the database on
        `conn`. A blob failure raises, so the caller's transaction (and its evidence row) is rolled back."""
        if data is None:
            h = hashlib.sha256()
            with file.open("rb") as fh:
                for chunk in iter(lambda: fh.read(1 << 20), b""):
                    h.update(chunk)
        else:
            h = hashlib.sha256(data)
            size = len(data)
        sha = h.hexdigest()
        dest = blobs.cache_path(sha)
        # A rollback after this point (a blob failure) leaves the cache file behind: harmless, content-addressed, and
        # reused by the next attach of the same bytes.
        if not dest.exists():
            dest.parent.mkdir(parents=True, exist_ok=True)
            fd, tmpname = tempfile.mkstemp(dir=dest.parent, suffix=".tmp")
            tmp = Path(tmpname)
            try:
                with os.fdopen(fd, "wb") as out:
                    if data is None:
                        with file.open("rb") as src:
                            shutil.copyfileobj(src, out)
                    else:
                        out.write(data)
                os.replace(tmp, dest)
            except BaseException:
                tmp.unlink(missing_ok=True)
                raise
        blobs.put(conn, sha, file if data is None else data)
        return sha, size, dest

    def finish_run(self, run_id, actual: str, verdict: str, observations=()) -> Run:
        if verdict not in VERDICTS + TRIAL_VERDICTS:
            raise Invalid(f"verdict must be one of {list(VERDICTS)} (official) or {list(TRIAL_VERDICTS)} (trial)")
        observations = [o for o in observations if o and o.strip()]
        if verdict == "pass" and observations:
            raise Invalid("a run with observations cannot pass; record fail or blocked, or open a question")
        known = known_values()
        actual = scrub(actual, known)
        observations = [scrub(o, known) for o in observations]
        with self.db.connect() as conn:
            run = self._run_row(conn, run_id, lock=True)
            if run["status"] != "running":
                raise Invalid(f"run {run['id']} is already finished")
            allowed = TRIAL_VERDICTS if run["kind"] == "trial" else VERDICTS
            if verdict not in allowed:
                raise Invalid(f"a {run['kind']} run's verdict is one of {list(allowed)}")
            vsteps = self._version_steps(conn, run)
            recorded = {x["step"]: x["status"] for x in
                        conn.execute("select step, status from run_steps where run_id = %s", (run["id"],))}
            if verdict in ("pass", "runnable"):
                for i in range(1, len(vsteps) + 1):
                    if i not in recorded:
                        raise Invalid(f"cannot {verdict}: step {i} has no result")
                    if recorded[i] != "passed":
                        raise Invalid(f"cannot {verdict}: step {i} is {recorded[i]}")
            elif verdict == "data_issue":
                if "data_issue" not in recorded.values():
                    raise Invalid("a data_issue verdict needs at least one data_issue step; record it: assay run step "
                                  f"{run['id']} <n> --status data_issue --reason \"which data was wrong, what was searched\"")
                real = [f"step {i} is {s}" for i, s in sorted(recorded.items()) if s in FAILING]
                if real:
                    raise Invalid(f"cannot finish data_issue: a product failure was seen ({'; '.join(real)}); "
                                  "finish with --verdict fail or blocked")
                self._fill_not_run(conn, run, vsteps, recorded)
            else:
                if verdict == "fail" and all(s == "passed" for s in recorded.values()):
                    named = sorted({int(n) for o in observations for n in re.findall(r"\bstep\s+(\d+)\b", o, re.I)}
                                   & set(recorded))
                    if named:
                        n = named[0]
                        raise Invalid(f"an observation names step {n}, which passed: if it did not match, record step {n} "
                                      f"as failed: assay run step {run['id']} {n} --status assertion_failed --actual … "
                                      "--reason …; otherwise state the observation without a step number")
                if verdict in ("fail", "blocked") and not observations and "data_issue" in recorded.values() and \
                        all(s in ("passed", "data_issue") for s in recorded.values()):
                    raise Invalid("the only problems are data issues: finish with --verdict data_issue")
                if verdict in ("fail", "blocked") and not observations and \
                        all(s == "passed" for s in recorded.values()):
                    raise Invalid(f"a {verdict} run needs at least one step that did not pass or one observation; "
                                  f"record the failing step: assay run step {run['id']} <n> --status "
                                  f"assertion_failed --actual … --reason …, or pass --observation \"…\"")
                self._fill_not_run(conn, run, vsteps, recorded)
            conn.execute("""update runs set status='finished', actual=%s, verdict=%s, observations=%s, finished_at=now()
                            where id=%s""", (actual, verdict, Jsonb(observations), run["id"]))
            # A run started without an execution got a standalone one-item execution; finishing the run finishes it.
            conn.execute("""update executions e set status = 'finished', finished_at = now()
                            from execution_items i
                            where i.id = %s and e.id = i.execution_id and e.status = 'open' and e.standalone""",
                         (run["execution_item_id"],))
            return self._run(conn, self._run_row(conn, run["id"]))

    def _fill_not_run(self, conn, run, vsteps, recorded) -> None:
        for i, vs in enumerate(vsteps, 1):
            if i not in recorded:
                conn.execute("""insert into run_steps (run_id, step, status, action, expected, actual, reason, app)
                                values (%s,%s,'not_run',%s,%s,'','',%s)""",
                             (run["id"], i, vs["action"], vs["expected"], vs.get("app")))

    def void_run(self, run_id, reason: str, replaced_by=None) -> Run:
        """Take a finished run out of every result (item verdict, coverage, reports) without deleting it: it stays
        visible, marked void with its reason. `replaced_by` is another run of the same test."""
        reason = scrub((reason or "").strip(), known_values())
        if not reason:
            raise Invalid("a void needs a reason: assay run void <run> --reason \"what was wrong\"")
        with self.db.connect() as conn:
            run = self._run_row(conn, run_id, lock=True)
            if run["status"] != "finished":
                raise Invalid(f"run {run['id']} is still running; only a finished run can be voided")
            if run["voided_at"]:
                raise Invalid(f"run {run['id']} is already void")
            rep = None
            if replaced_by:
                rep = self._run_row(conn, replaced_by)
                if rep["id"] == run["id"]:
                    raise Invalid("a run cannot be replaced by itself")
                if rep["test_key"] != run["test_key"] or rep["project_id"] != run["project_id"]:
                    raise Invalid(f"--replaced-by must be a run of the same test ({run['test_key']}); "
                                  f"{rep['id']} is a run of {rep['test_key']}")
            conn.execute("update runs set voided_at = now(), void_reason = %s, replaced_by = %s where id = %s",
                         (reason, rep["id"] if rep else None, run["id"]))
            return self._run(conn, self._run_row(conn, run["id"]))

    def evidence_file(self, evidence_id) -> tuple[Path, str]:
        """The stored file of one evidence record and its media type. Only files inside the evidence store are
        ever returned, whatever the record's path says."""
        eid = self._uuid(evidence_id, "evidence id")
        with self.db.connect() as conn:
            row = conn.execute("select sha256, media_type from evidence where id = %s", (eid,)).fetchone()
        if not row:
            raise NotFound(f"evidence {eid} does not exist")
        expected = blobs.cache_path(row["sha256"])  # derived, never the row's path
        if expected.is_file():
            return expected, row["media_type"]
        with self.db.connect() as conn:
            if blobs.has(conn, row["sha256"]):
                blobs.stream_to(conn, row["sha256"], expected)
                return expected, row["media_type"]
        raise NotFound(f"evidence {eid} has no file here and no copy in the database; "
                       "run assay evidence sync where it was recorded")

    def run_step_times(self, run_id) -> list[tuple]:
        """[(step, when it was recorded)] of a run, in step order (database time)."""
        with self.db.connect() as conn:
            return [(r["step"], r["recorded_at"]) for r in conn.execute(
                "select step, recorded_at from run_steps where run_id = %s and recorded_at is not null order by step",
                (str(run_id),)).fetchall()]

    def get_run(self, run_id) -> Run:
        with self.db.connect() as conn:
            return self._run(conn, self._run_row(conn, run_id))

    def list_runs(self, test_key: str | None = None, project: str | None = None, kind: str | None = "official") -> list[Run]:
        with self.db.connect() as conn:
            test_id = None
            if test_key:
                pid = self._project_row(conn, project)["id"] if project else None
                try:
                    test_id = self._resolve_key(conn, "test", test_key, pid)["id"]
                except NotFound:
                    return []  # an unknown test has no runs
            rows = conn.execute(RUN_SELECT + """ where (%s::uuid is null or t.id = %s) and (%s::text is null or p.key = %s)
                                and (%s::text is null or r.kind = %s)
                                order by r.created_at desc""", (test_id, test_id, project, project, kind, kind)).fetchall()
            return self._runs(conn, rows)
