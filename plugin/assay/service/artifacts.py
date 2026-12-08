"""Artifacts: versioned documents (analysis, review, report, ...) a session produces."""
from __future__ import annotations

import re

from psycopg.types.json import Jsonb

from assay.errors import Invalid, NotFound
from assay.models import Artifact, ArtifactVersion, RefTarget, parse_ref
from assay.secrets import known_values, scrub
from assay.service.base import ServiceBase
from assay.service.sessions import resolve_session

KINDS = ("analysis", "grooming", "test_design", "review", "coverage", "pr_check", "handoff_spec",
         "execution_report", "exploration_report", "note")
MAX_BODY_BYTES = 1024 * 1024
KEY_RE = re.compile(r"^(.+)-D(\d+)$")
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
                target, rel = parse_ref(text, lambda kind, key: self._resolve_key(conn, project_id, kind, key))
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
                    session_id = resolve_session(conn, session, project)["id"]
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

    def get_artifact(self, key: str, version: int | None = None) -> tuple[Artifact, ArtifactVersion]:
        with self.db.connect() as conn:
            art = _artifact(self._artifact_row(conn, key))
            if version is None or version == art.latest.version:
                return art, art.latest
            row = conn.execute(V_SELECT + " where v.artifact_id = %s and v.version = %s",
                               (art.id, version)).fetchone()
            if not row:
                raise NotFound(f"artifact {key} has no version {version}")
            return art, _version(row, art.key, art.kind)

    def artifact_history(self, key: str) -> list[ArtifactVersion]:
        with self.db.connect() as conn:
            art = _artifact(self._artifact_row(conn, key))
            rows = conn.execute(V_SELECT + " where v.artifact_id = %s order by v.version", (art.id,)).fetchall()
        return [_version(r, art.key, art.kind) for r in rows]

    def list_artifacts(self, project: str, session: str | None = None, kind: str | None = None) -> list[Artifact]:
        with self.db.connect() as conn:
            p = self._project_row(conn, project)
            where, params = ["a.project_id = %s"], [p["id"]]
            if session:
                where.append("a.session_id = %s")
                params.append(resolve_session(conn, session, project)["id"])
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
