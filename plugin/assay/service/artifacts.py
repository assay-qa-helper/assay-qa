"""Artifacts: versioned documents (analysis, review, report, ...) a session produces."""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import replace
from pathlib import Path

from psycopg.types.json import Jsonb

from assay import paths, pr_drafts
from assay.errors import Invalid, NotFound
from assay.models import Artifact, ArtifactVersion, RefTarget, parse_ref
from assay.secrets import known_values, scrub
from assay.service.base import ServiceBase
from assay.trackers import keys_for_settings

KINDS = ("analysis", "grooming", "test_design", "review", "coverage", "pr_check", "handoff_spec",
         "execution_report", "exploration_report", "note", "kb_check")
IMPORT_KINDS = ("import_preview", "import_applied")  # written by `assay import` only, never saved by hand
MAX_BODY_BYTES = 1024 * 1024
KEY_RE = re.compile(r"^(.+)-D(\d+)$")
PR_REF_RE = re.compile(r"^(?:[^/\s#!]+/[^/\s#!]+#\d+|[^/\s#!]+(?:/[^/\s#!]+)+!\d+)$")
ITEM_LINE_RE = re.compile(r"\*\*Item:\*\*\s*(\S+)")
A_SELECT = """select a.*, p.key as project_key, s.key as session_key,
                     v.version, v.title, v.body_md, v.data, v.status, v.agent_run_id, v.created_at as v_created_at,
                     u.name as author,
                     (select max(version) from artifact_versions where artifact_id = a.id and status = 'approved')
                       as approved_version
              from artifacts a join projects p on p.id = a.project_id
              left join sessions s on s.id = a.session_id
              join lateral (select * from artifact_versions where artifact_id = a.id
                            order by version desc limit 1) v on true
              join users u on u.id = v.author_id"""
V_SELECT = """select v.*, u.name as author from artifact_versions v join users u on u.id = v.author_id"""


def _version(row, artifact_key: str, kind: str) -> ArtifactVersion:
    return ArtifactVersion(artifact_key, kind, row["version"], row["title"], row["body_md"], row["data"],
                           row["status"], row["author"], row["agent_run_id"], row["created_at"])


def _artifact(r) -> Artifact:
    latest = ArtifactVersion(r["key"], r["kind"], r["version"], r["title"], r["body_md"], r["data"], r["status"],
                             r["author"], r["agent_run_id"], r["v_created_at"])
    return Artifact(r["id"], r["key"], r["project_key"], r["session_key"], r["kind"], r["created_at"], latest,
                    r["approved_version"])


def _scrub_json(value, known):
    if isinstance(value, str):
        return scrub(value, known)
    if isinstance(value, list):
        return [_scrub_json(v, known) for v in value]
    if isinstance(value, dict):
        return {k: _scrub_json(v, known) for k, v in value.items()}
    return value


def _item_key(fmt, token: str) -> str | None:
    """The key a PR check's `**Item:**` token starts with, read with the project's key format: its optional prefix()
    first (the Jira/YouTrack form reads `ACME-12)` or `ACME-12abc` as before key formats), else a key found at the
    start, else the whole token without trailing punctuation. A format that fails names no item: saving the check
    never fails over it."""
    try:
        prefix = getattr(fmt, "prefix", None)
        key = prefix(token) if callable(prefix) else None
        if key:
            return key
        found = fmt.find(token)
        return found[0].key if found and found[0].start == 0 else fmt.parse(token.rstrip(".,;:)]}>—"))
    except Exception:  # noqa: BLE001
        return None


def _split_key(key: str) -> tuple[str, int]:
    m = KEY_RE.match(key or "")
    if not m:
        raise Invalid(f"'{key}' is not an artifact key (expected like ACME-D3)")
    return m.group(1), int(m.group(2))


class ArtifactsMixin(ServiceBase):
    def _artifact_row(self, conn, key: str, project_id=None, lock: bool = False):
        project, seq = _split_key(key)
        if lock:
            conn.execute("""select 1 from artifacts a join projects p on p.id = a.project_id
                            where p.key = %s and a.seq = %s for update of a""", (project, seq))
        row = conn.execute(A_SELECT + " where p.key = %s and a.seq = %s", (project, seq)).fetchone()
        if not row:  # an old key (an import renumbered it) follows its alias, as every other kind does
            try:
                found = self._resolve_key(conn, "artifact", key, project_id)
            except NotFound:
                found = None
            if found:
                row = conn.execute(A_SELECT + " where a.id = %s", (found["id"],)).fetchone()
        if not row or (project_id is not None and row["project_id"] != project_id):
            raise NotFound(f"artifact {key} does not exist")
        return row

    def _finding_refs(self, conn, project_id, data: dict) -> list[tuple[RefTarget, str, str]]:
        out = []
        findings = data.get("findings")
        if findings is None:
            return out
        if not isinstance(findings, list):
            raise Invalid("data.findings must be a list")
        for i, finding in enumerate(findings):
            if not isinstance(finding, dict):
                continue
            texts = finding.get("refs") or []
            if not isinstance(texts, list) or not all(isinstance(t, str) for t in texts):
                raise Invalid(f"data.findings[{i}].refs must be a list of strings")
            for text in texts:
                target, rel = parse_ref(text, lambda kind, key: self._resolve_ref_key(conn, project_id, kind, key))
                out.append((target, rel, f"finding:{finding.get('id', i)}"))
        return out

    def save_artifact(self, project: str, *, session: str | None = None, kind: str | None = None,
                      artifact: str | None = None, title: str, body_md: str, data: dict | None = None,
                      refs=(), agent_run_id=None) -> tuple[Artifact, bool]:
        """A new artifact (`session` and `kind`) or a new version of one (`artifact`, a key). Saving content equal to
        the latest version writes nothing and returns `unchanged` True."""
        if artifact and (session or kind):
            raise Invalid("give an artifact key (a new version) or a session and kind (a new artifact), not both")
        if not artifact and not (kind and (session or agent_run_id)):
            raise Invalid("a new artifact needs --session and --kind; a new version needs --artifact")
        if kind is not None and kind not in KINDS:
            raise Invalid(f"artifact kind must be one of {list(KINDS)}")
        if data is not None and not isinstance(data, dict):
            raise Invalid("artifact data must be an object")
        if not title or not title.strip():
            raise Invalid("an artifact needs a title")
        known = known_values()
        title = scrub(title.strip(), known)
        body_md = scrub(body_md or "", known)
        data = _scrub_json(data or {}, known)
        if not body_md.strip():
            raise Invalid("an artifact needs a body")
        if len(body_md.encode("utf-8")) > MAX_BODY_BYTES:
            raise Invalid("an artifact body is at most 1 MB")
        with self.db.connect() as conn:
            p = self._project_row(conn, project)
            conn.execute("select id from projects where id = %s for update", (p["id"],))
            run_ref, run_session = self._provenance(conn, p["id"], agent_run_id)
            found = self._finding_refs(conn, p["id"], data)
            if artifact:
                row = self._artifact_row(conn, artifact, p["id"], lock=True)
                if (row["title"], row["body_md"], row["data"]) == (title, body_md, data):
                    return _artifact(row), True
                art_id, version, key = row["id"], row["version"] + 1, row["key"]
            else:
                if session:
                    session_id = self._session_row(conn, session, project)["id"]
                else:
                    session_id = run_session
                    if session_id is None:
                        raise Invalid("the agent run has no session; pass --session")
                seq = conn.execute("select coalesce(max(seq), 0) + 1 as n from artifacts where project_id = %s",
                                   (p["id"],)).fetchone()["n"]
                key = f"{project}-D{seq}"
                art_id = conn.execute("""insert into artifacts (project_id, session_id, kind, key, seq)
                                         values (%s,%s,%s,%s,%s) returning id""",
                                      (p["id"], session_id, kind, key, seq)).fetchone()["id"]
                version = 1
                if kind == "pr_check":
                    self._link_pr_session(conn, p["id"], session_id, data, body_md)
            conn.execute("""insert into artifact_versions (artifact_id, version, title, body_md, data, status, author_id,
                                                           agent_run_id)
                            values (%s,%s,%s,%s,%s,'draft',%s,%s)""",
                         (art_id, version, title, body_md, Jsonb(data), self.actor.id, run_ref))
            source = RefTarget("artifact", art_id, version)
            for target, rel in refs:
                self._insert_ref(conn, p["id"], source, rel, target)
            for target, rel, note in found:
                self._insert_ref(conn, p["id"], source, rel, target, note)
            return _artifact(self._artifact_row(conn, key)), False

    def _write_import_artifact(self, conn, project_id, kind: str, title: str, body_md: str, data: dict) -> str:
        """An `import_preview` or `import_applied` artifact (no session), inside the caller's transaction; its key.
        Takes the project's next artifact seq at the time of the call."""
        if kind not in IMPORT_KINDS:
            raise Invalid(f"an import artifact is one of {list(IMPORT_KINDS)}")
        known = known_values()
        title, body_md, data = scrub(title, known), scrub(body_md, known), _scrub_json(data, known)
        if len(body_md.encode("utf-8")) > MAX_BODY_BYTES:
            body_md = body_md.encode("utf-8")[:MAX_BODY_BYTES - 200].decode("utf-8", "ignore") + \
                "\n\n(truncated: the full plan is in the artifact's data)\n"
        p = conn.execute("select key from projects where id = %s for update", (project_id,)).fetchone()
        seq = conn.execute("select coalesce(max(seq), 0) + 1 as n from artifacts where project_id = %s",
                           (project_id,)).fetchone()["n"]
        key = f"{p['key']}-D{seq}"
        art_id = conn.execute("insert into artifacts (project_id, kind, key, seq) values (%s,%s,%s,%s) returning id",
                              (project_id, kind, key, seq)).fetchone()["id"]
        conn.execute("""insert into artifact_versions (artifact_id, version, title, body_md, data, status, author_id)
                        values (%s, 1, %s, %s, %s, 'draft', %s)""",
                     (art_id, title, body_md, Jsonb(data), self.actor.id))
        return key

    def _link_pr_session(self, conn, project_id, pr_session_id, data: dict, body_md: str) -> None:
        """A pull-request check that names a story (`data.items`, else the comment's `**Item:**` line) relates its PR
        session to that story's session, when the story has one. Nothing is created for a story without a session."""
        pr = conn.execute("select id, subject_kind from sessions where id = %s", (pr_session_id,)).fetchone()
        if not pr or pr["subject_kind"] != "pr":
            return
        items = data.get("items") if isinstance(data.get("items"), list) else []
        if isinstance(data.get("item"), str):
            items = [data["item"], *items]
        if not items and (m := ITEM_LINE_RE.search(body_md)):
            settings = conn.execute("select settings from projects where id = %s", (project_id,)).fetchone()["settings"]
            key = _item_key(keys_for_settings(settings), m.group(1))
            if key:
                items = [key]
        for item in dict.fromkeys(i.strip() for i in items if isinstance(i, str) and i.strip()):
            story = conn.execute("""select id from sessions where project_id = %s and subject_kind = 'story'
                                    and subject_ref = %s and merged_into is null
                                    order by (lifecycle = 'open') desc, created_at desc, seq desc limit 1""",
                                 (project_id, item)).fetchone()
            if story and not conn.execute("""select 1 from refs where from_kind = 'session' and from_id = %s
                                             and rel = 'relates_to' and to_kind = 'session' and to_id = %s""",
                                          (pr_session_id, story["id"])).fetchone():
                self._insert_ref(conn, project_id, RefTarget("session", pr_session_id, None), "relates_to",
                                 RefTarget("session", story["id"], None))

    def get_artifact(self, key: str, version: int | None = None) -> tuple[Artifact, ArtifactVersion]:
        with self.db.connect() as conn:
            art = _artifact(self._artifact_row(conn, key))
            posts = self._posts_by_version(conn, art.id)
            art = replace(art, latest=replace(art.latest, posts=posts.get(art.latest.version, [])))
            if version is None or version == art.latest.version:
                return art, art.latest
            row = conn.execute(V_SELECT + " where v.artifact_id = %s and v.version = %s",
                               (art.id, version)).fetchone()
            if not row:
                raise NotFound(f"artifact {key} has no version {version}")
            return art, replace(_version(row, art.key, art.kind), posts=posts.get(version, []))

    def artifact_history(self, key: str) -> list[ArtifactVersion]:
        with self.db.connect() as conn:
            art = _artifact(self._artifact_row(conn, key))
            rows = conn.execute(V_SELECT + " where v.artifact_id = %s order by v.version", (art.id,)).fetchall()
            posts = self._posts_by_version(conn, art.id)
        return [replace(_version(r, art.key, art.kind), posts=posts.get(r["version"], [])) for r in rows]

    def list_artifacts(self, project: str, session: str | None = None, kind: str | None = None) -> list[Artifact]:
        with self.db.connect() as conn:
            p = self._project_row(conn, project)
            where, params = ["a.project_id = %s"], [p["id"]]
            if session:
                where.append("a.session_id = %s")
                params.append(self._session_row(conn, session, project)["id"])
            if kind:
                where.append("a.kind = %s")
                params.append(kind)
            rows = conn.execute(A_SELECT + " where " + " and ".join(where) + " order by a.seq", params).fetchall()
        return [_artifact(r) for r in rows]

    def approve_artifact(self, key: str, version: int, note: str | None = None) -> Artifact:
        """Approve a version; an earlier approved version becomes superseded. (`note` is for the caller to show;
        the tables have no column for it.)"""
        with self.db.connect() as conn:
            row = self._artifact_row(conn, key, lock=True)
            v = conn.execute("select * from artifact_versions where artifact_id = %s and version = %s",
                             (row["id"], version)).fetchone()
            if not v:
                raise NotFound(f"artifact {key} has no version {version}")
            if v["status"] == "superseded":
                raise Invalid(f"version {version} of {key} is superseded; approve a newer version")
            if row["approved_version"] is not None and row["approved_version"] > version:
                raise Invalid(f"version {row['approved_version']} of {key} is already approved")
            conn.execute("""update artifact_versions set status = 'superseded'
                            where artifact_id = %s and status = 'approved' and version < %s""", (row["id"], version))
            conn.execute("update artifact_versions set status = 'approved' where id = %s", (v["id"],))
            return _artifact(self._artifact_row(conn, key))

    def record_post(self, key: str, version: int, file: Path, target: str, url: str | None = None) -> dict:
        """Record that a version's text was posted to `target`. The file must be that version's body, with CRLF or
        CR line endings read as LF (as saved bodies are); any other difference is refused."""
        file = Path(file)
        if not target or not target.strip():
            raise Invalid("a post needs a target (owner/name#n or a tracker key)")
        try:
            digest = pr_drafts.sha256_of(file)
        except OSError as exc:
            raise Invalid(f"cannot read {file}: {exc.strerror or exc}") from exc
        with self.db.connect() as conn:
            row = self._artifact_row(conn, key, lock=True)
            v = conn.execute("select * from artifact_versions where artifact_id = %s and version = %s",
                             (row["id"], version)).fetchone()
            if not v:
                raise NotFound(f"artifact {key} has no version {version}")
            if hashlib.sha256(v["body_md"].encode()).hexdigest() != digest:
                raise Invalid(f"{file} differs from {row['key']} v{version}; save it as a new version first "
                              f"(assay artifact save --artifact {row['key']} --file {file})")
            post = conn.execute("""insert into artifact_posts (artifact_version_id, target, url, sha256, posted_by)
                                   values (%s,%s,%s,%s,%s) returning id, target, url, sha256, posted_at""",
                                (v["id"], target.strip(), url, digest, self.actor.id)).fetchone()
        return {"artifact": row["key"], "version": version, "target": post["target"], "url": post["url"],
                "sha256": post["sha256"], "posted_by": self.actor.name, "posted_at": post["posted_at"].isoformat()}

    def _posts_by_version(self, conn, artifact_id) -> dict[int, list[dict]]:
        out: dict[int, list[dict]] = {}
        for r in conn.execute("""select v.version, p.target, p.url, u.name as posted_by, p.posted_at
                                 from artifact_posts p join artifact_versions v on v.id = p.artifact_version_id
                                 join users u on u.id = p.posted_by where v.artifact_id = %s
                                 order by p.posted_at, p.id""", (artifact_id,)).fetchall():
            out.setdefault(r["version"], []).append({"target": r["target"], "url": r["url"],
                                                     "posted_by": r["posted_by"],
                                                     "posted_at": r["posted_at"].isoformat()})
        return out

    def import_pr_drafts(self, project: str, assign: dict[str, str] | None = None, skip: set[str] | None = None,
                         dry_run: bool = False) -> dict:
        """Turn PR comment drafts left in the temp folder into `pr_check` artifacts of their PR sessions."""
        assign, skip = dict(assign or {}), set(skip or ())
        tmp = paths.tmp_dir()
        for name, ref in assign.items():
            if "/" in name or not name.startswith("pr-check-") or not (tmp / name).is_file():
                raise Invalid(f"{name} is not a pr-check draft in {tmp}")
            if not PR_REF_RE.match(ref):
                raise Invalid(f"'{ref}' is not a pull request reference (expected owner/name#n)")
        skipped_file = paths.home() / "state" / "pr-drafts-skipped.json"
        try:
            remembered = set(json.loads(skipped_file.read_text()))
        except (OSError, ValueError):
            remembered = set()
        with self.db.connect() as conn:
            p = self._project_row(conn, project)
            rows = conn.execute("""select subject_ref, key from sessions where project_id = %s and subject_kind = 'pr'
                                   order by created_at desc, seq desc""", (p["id"],)).fetchall()
        newest: dict[str, str] = {}
        for r in rows:
            newest.setdefault(r["subject_ref"].lower(), r["key"])
        found = pr_drafts.scan(tmp, {r["subject_ref"] for r in rows})
        todo = [(f["file"], f["ref"]) for f in found["identified"] if f["file"] not in assign]
        todo += list(assign.items())
        unidentified = [u for u in found["unidentified"] if u["file"] not in assign]
        out = {"imported": [], "already_imported": [], "unidentified": [], "skipped": []}
        for name in sorted(skip):
            if name not in remembered:
                out["skipped"].append(name)
        remembered |= skip
        if skip and not dry_run:
            skipped_file.parent.mkdir(parents=True, exist_ok=True)
            skipped_file.write_text(json.dumps(sorted(remembered)))
        out["unidentified"] = [u for u in unidentified if u["file"] not in remembered]
        for name, ref in sorted(todo):
            if name in remembered:
                continue
            path = tmp / name
            digest = pr_drafts.sha256_of(path)
            session = newest.get(ref.lower())
            if session and self._draft_imported(session, project, digest):
                out["already_imported"].append({"file": name, "ref": ref, "artifact": self._draft_imported(
                    session, project, digest)})
                continue
            if dry_run:
                out["imported"].append({"file": name, "ref": ref, "session": session, "artifact": None})
                continue
            if not session:
                session = self.open_session(project, ref, "pr", "pr", subject_kind="pr", new=True).key
                self.close_session(session, project)
                newest[ref.lower()] = session
            try:
                art, _ = self.save_artifact(
                    project, session=session, kind="pr_check", title=f"PR check {ref}",
                    body_md=path.read_text(encoding="utf-8", errors="replace"),
                    data={"posting": "not_recorded", "imported_from": name, "sha256": digest})
            except Invalid as exc:
                out["unidentified"].append({"file": name, "reason": str(exc)})
                continue
            out["imported"].append({"file": name, "ref": ref, "session": session, "artifact": art.key})
        return out

    def _draft_imported(self, session: str, project: str, digest: str) -> str | None:
        with self.db.connect() as conn:
            sid = self._session_row(conn, session, project)["id"]
            row = conn.execute("""select a.key from artifacts a join artifact_versions v on v.artifact_id = a.id
                                  where a.session_id = %s and a.kind = 'pr_check'
                                    and (v.data->>'sha256' = %s
                                         or encode(sha256(convert_to(v.body_md, 'UTF8')), 'hex') = %s)
                                  order by a.seq limit 1""", (sid, digest, digest)).fetchone()
        return row["key"] if row else None
