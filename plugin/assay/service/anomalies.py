"""Anomalies: what the explorer finds odd while it explores — an error, slowness, a passive security sign, anything
else strange. Any agent may record one; the user decides each (dismiss with a reason, or a bug drafted from it).
One open record per cause within an exploration: the same cause seen again raises its count. Text is redacted before
it is stored, so a leaked secret is described, never kept."""
from __future__ import annotations

import re
from urllib.parse import urlparse

from psycopg.types.json import Jsonb

from assay import secrets
from assay.errors import Invalid, NotFound
from assay.models import Anomaly
from assay.service.base import ServiceBase

ANOMALY_CATEGORIES = ("error", "slow", "security", "other")
ANOMALY_STATUSES = ("open", "dismissed", "bug")
REDACTED = "‹redacted›"

_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)
_OPAQUE = re.compile(r"(?=[A-Za-z0-9_-]*\d)[A-Za-z0-9_-]{16,}")
_HEX = re.compile(r"\b(?=[0-9a-f]*\d)(?=[0-9a-f]*[a-f])[0-9a-f]{8,}\b", re.I)
_QUERY = re.compile(r"\?[^\s\"']*")
_QUOTED = re.compile(r"\"[^\"\n]*\"|'[^'\n]*'")
# A name that says its value is a secret. The secret word is a whole part of the name (api_key, X-Api-Key,
# sessionid, accessToken), so author, keyword, sort_key or authorId are left alone.
_WORDS = r"token|secret|password|passwd|pwd|auth|authorization|session|sessionid|sid|jwt|signature|apikey|otp"
_KEY = r"(?:api|access|secret|private)[_-]?key"
_SECRET_NAME = (rf"(?:(?:[A-Za-z0-9]+[_-])*(?:{_WORDS}|{_KEY})(?:[_-](?:id|value|hash))?|key"
                r"|[a-z0-9]+(?:Token|Secret|Password|Passwd|Signature|ApiKey|SessionId))")
_SECRET_NAME_ONLY = re.compile(rf"^{_SECRET_NAME}$", re.I)
_AUTH_HEADER = re.compile(r"\b((?:proxy-)?authorization\s*[:=]\s*)(?:[A-Za-z]+\s+)?[^\s,;\"']+", re.I)
_PAIR = re.compile(rf"(?<![A-Za-z0-9_-])([\"']?)({_SECRET_NAME})\1(\s*[:=]\s*)(\"[^\"\n]*\"|'[^'\n]*'|[^&\s;,\"'}}]+)",
                   re.I)
_USERINFO = re.compile(r"(://)[^/\s:@]+:[^/\s@]+@")
_BEARER = re.compile(r"(Bearer\s+)[A-Za-z0-9._~+/=-]{8,}", re.I)
_JWT = re.compile(r"eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]*")


def _url_pattern(url: str | None) -> str:
    """The place without what varies: no host, query or fragment; ids in the path become `:id`."""
    path = urlparse((url or "").strip()).path
    parts = [":id" if s.isdigit() or _UUID.fullmatch(s) or _OPAQUE.fullmatch(s) else s for s in path.split("/")]
    return "/".join(parts).rstrip("/").lower()


def _message_pattern(message: str | None) -> str:
    """The message without what varies between sightings of one cause: query strings, ids (UUIDs, hex and opaque
    runs), quoted values and numbers."""
    text = _QUERY.sub("", (message or "").lower())
    text = _QUOTED.sub('"…"', text)
    text = _UUID.sub(":id", text)
    text = _HEX.sub(":id", text)
    text = re.sub(r"(?<![a-z0-9_-])(?=[a-z0-9_-]*\d)[a-z0-9_-]{16,}(?![a-z0-9_-])", ":id", text)
    return " ".join(re.sub(r"\d+", "#", text).split())[:200]


def anomaly_signature(category: str, url: str | None, message: str | None) -> str:
    """The cause of an anomaly: two sightings with the same signature are the same anomaly."""
    return f"{category}|{_url_pattern(url)}|{_message_pattern(message)}"


def redact_anomaly_text(text: str | None) -> str | None:
    """Mask secrets in text about to be stored: the known secret values, bearer tokens, JWT-shaped strings, and the
    values of keys whose name says they hold a secret (in JSON, a query string or a cookie)."""
    if text is None:
        return None
    if not isinstance(text, str):
        raise Invalid("an anomaly's title, detail, url, message and repro are text")
    out = secrets.scrub(text) or ""
    out = _USERINFO.sub(rf"\1{REDACTED}@", out)
    out = _AUTH_HEADER.sub(rf"\1{REDACTED}", out)
    out = _PAIR.sub(_mask_pair, out)
    out = _BEARER.sub(rf"\1{REDACTED}", out)
    return _JWT.sub(REDACTED, out)


def _mask_pair(m) -> str:
    quote, name, sep, value = m.group(1), m.group(2), m.group(3), m.group(4)
    if value == REDACTED:
        return m.group(0)
    masked = f'{value[0]}{REDACTED}{value[0]}' if value[:1] in "\"'" else REDACTED
    return f"{quote}{name}{quote}{sep}{masked}"


def redact_anomaly_url(url: str | None) -> str | None:
    """A URL about to be stored: as `redact_anomaly_text`, and a long opaque path segment (a reset or magic-link
    token) is masked too. An id (digits, a UUID) is not a secret and stays."""
    out = redact_anomaly_text(url)
    if not out:
        return out
    head, sep, rest = out.partition("?")
    scheme, mark, path = head.rpartition("://")
    parts = [REDACTED if _OPAQUE.fullmatch(s) and not _UUID.fullmatch(s) else s for s in path.split("/")]
    return f"{scheme}{mark}{'/'.join(parts)}{sep}{rest}"


def _redact(value):
    if isinstance(value, str):
        return redact_anomaly_text(value)
    if isinstance(value, dict):
        return {k: (REDACTED if isinstance(k, str) and _SECRET_NAME_ONLY.match(k) and not isinstance(v, (dict, list))
                    else _redact(v)) for k, v in value.items()}
    if isinstance(value, list):
        return [_redact(v) for v in value]
    return value


SELECT = """select a.*, p.key as project_key, ar.key as area_key, b.key as bug_key, u.name as created_by_name,
                   d.name as decided_by_name
            from anomalies a join projects p on p.id = a.project_id join users u on u.id = a.created_by
            left join areas ar on ar.id = a.area_id left join bugs b on b.id = a.bug_id
            left join users d on d.id = a.decided_by"""


class AnomaliesMixin(ServiceBase):
    def _anomaly(self, conn, row) -> Anomaly:
        evidence = [str(r["evidence_id"]) for r in conn.execute(
            """select ae.evidence_id from anomaly_evidence ae join evidence e on e.id = ae.evidence_id
               where ae.anomaly_id = %s order by e.created_at, e.id""", (row["id"],))]
        before = conn.execute("""select key, decision_note from anomalies
                                 where project_id = %s and category = %s and signature = %s and status = 'dismissed'
                                   and created_at < %s order by created_at desc limit 1""",
                              (row["project_id"], row["category"], row["signature"], row["created_at"])).fetchone()
        return Anomaly(row["key"], row["project_key"], row["category"], row["title"], row["detail"], row["url"],
                       row["signature"], row["area_key"], row["role"], row["environment"],
                       dict(row["numbers"] or {}), row["repro"], row["repeated"], row["seen_count"], row["status"],
                       row["decision_note"], row["bug_key"], before["key"] if before else None,
                       before["decision_note"] if before else None,
                       str(row["exploration_id"]) if row["exploration_id"] else None, evidence,
                       row["created_by_name"], row["created_at"], row["last_seen_at"], row["decided_by_name"],
                       row["decided_at"])

    def _anomaly_row(self, conn, key: str, lock: bool = False):
        found = self._resolve_key(conn, "anomaly", key, missing=f"anomaly {key} does not exist")
        return conn.execute(SELECT + " where a.id = %s" + (" for update of a" if lock else ""),
                            (found["id"],)).fetchone()

    def _link_anomaly_evidence(self, conn, anomaly_id, project_id, evidence_ids) -> None:
        for eid in evidence_ids or ():
            ev = conn.execute("select id, project_id from evidence where id = %s",
                              (self._uuid(eid, "evidence id"),)).fetchone()
            if not ev or ev["project_id"] != project_id:
                raise NotFound(f"evidence {eid} does not exist in this project")
            conn.execute("insert into anomaly_evidence (anomaly_id, evidence_id) values (%s,%s) on conflict do nothing",
                         (anomaly_id, ev["id"]))

    def record_anomaly(self, project: str, category: str, title: str, detail: str, url: str | None,
                       message: str | None, *, area: str | None = None, role: str | None = None,
                       environment: str | None = None, numbers: dict | None = None, repro: str | None = None,
                       repeated: bool | None = None, exploration_id: str | None = None,
                       session_ref: str | None = None, source_id: str | None = None, evidence_ids=(),
                       agent_run_id: str | None = None) -> dict:
        """Record a sighting. The same cause (category, place and message pattern) still open in the same exploration
        raises that record's count instead: `created` says which happened."""
        if category not in ANOMALY_CATEGORIES:
            raise Invalid(f"an anomaly's category is one of {list(ANOMALY_CATEGORIES)}, not '{category}'")
        if not isinstance(title, str) or not title.strip():
            raise Invalid("an anomaly needs a title")
        if numbers is not None and not isinstance(numbers, dict):
            raise Invalid("an anomaly's numbers must be an object")
        numbers = numbers or {}
        if category == "slow" and not all(isinstance(numbers.get(k), (int, float)) and not isinstance(numbers.get(k), bool)
                                          for k in ("duration_ms", "threshold_ms")):
            raise Invalid("a slow anomaly needs numbers.duration_ms and numbers.threshold_ms")
        if repeated is not None and not isinstance(repeated, bool):
            raise Invalid("repeated is true, false or left out")
        # the cause is computed from the redacted text, so what is stored and what is compared are the same
        for name, text in (("detail", detail), ("url", url), ("message", message), ("repro", repro)):
            if text is not None and not isinstance(text, str):
                raise Invalid(f"an anomaly's {name} is text")
        signature = anomaly_signature(category, redact_anomaly_text(url), redact_anomaly_text(message))
        with self.db.connect() as conn:
            p = self._project_row(conn, project)
            area_id = None
            if area:
                live = self._live_area_key(conn, area, p["id"])
                area_id = self._resolve_in_project(conn, "area", live, p["id"], f"area {area} does not exist",
                                                   f"area {area} belongs to another project")["id"]
            exp_id = None
            if exploration_id:
                e = conn.execute("select id, project_id, session_id from explorations where id = %s",
                                 (self._uuid(exploration_id, "exploration id"),)).fetchone()
                if not e or e["project_id"] != p["id"]:
                    raise NotFound(f"exploration {exploration_id} does not exist in {project}")
                exp_id = e["id"]
            src_id = None
            if source_id:
                s = conn.execute("select id, project_id from sources where id = %s",
                                 (self._uuid(source_id, "source id"),)).fetchone()
                if not s or s["project_id"] != p["id"]:
                    raise NotFound(f"source {source_id} does not exist in {project}")
                src_id = s["id"]
            run_ref, session_id = self._provenance(conn, p["id"], agent_run_id)
            if session_ref:
                session_id = self._session_row(conn, session_ref, project)["id"]
            conn.execute("select id from projects where id = %s for update", (p["id"],))
            # One open record per cause within an exploration; without one (story mode), within the session.
            same = None
            if exp_id:
                same = conn.execute("""select id, key from anomalies where project_id = %s and exploration_id = %s
                                       and category = %s and signature = %s and status = 'open' for update""",
                                    (p["id"], exp_id, category, signature)).fetchone()
            elif session_id:
                same = conn.execute("""select id, key from anomalies where project_id = %s and session_id = %s
                                       and exploration_id is null and category = %s and signature = %s
                                       and status = 'open' order by seq limit 1 for update""",
                                    (p["id"], session_id, category, signature)).fetchone()
            if same:
                conn.execute("""update anomalies set seen_count = seen_count + 1, last_seen_at = now(),
                                       repeated = case when %s or repeated then true else coalesce(repeated, %s) end
                                where id = %s""", (repeated is True, repeated, same["id"]))
                self._link_anomaly_evidence(conn, same["id"], p["id"], evidence_ids)
                return {"anomaly": self._anomaly(conn, self._anomaly_row(conn, same["key"])).to_dict(),
                        "created": False}
            seq = conn.execute("select coalesce(max(seq), 0) + 1 as n from anomalies where project_id = %s",
                               (p["id"],)).fetchone()["n"]
            key = f"{project}-N{seq}"
            aid = conn.execute(
                """insert into anomalies (project_id, key, seq, category, title, detail, url, signature, area_id, role,
                                          environment, numbers, repro, repeated, exploration_id, session_id, source_id,
                                          agent_run_id, created_by)
                   values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) returning id""",
                (p["id"], key, seq, category, redact_anomaly_text(title.strip()), redact_anomaly_text(detail or ""),
                 redact_anomaly_url(url), signature, area_id, role, environment,
                 Jsonb(_redact(numbers)), redact_anomaly_text(repro), repeated, exp_id, session_id, src_id, run_ref,
                 self.actor.id)).fetchone()["id"]
            self._link_anomaly_evidence(conn, aid, p["id"], evidence_ids)
            return {"anomaly": self._anomaly(conn, self._anomaly_row(conn, key)).to_dict(), "created": True}

    def get_anomaly(self, key: str) -> Anomaly:
        with self.db.connect() as conn:
            return self._anomaly(conn, self._anomaly_row(conn, key))

    def list_anomalies(self, project: str, status: str | None = "open", category: str | None = None,
                       area: str | None = None, exploration_id: str | None = None,
                       session: str | None = None) -> list[Anomaly]:
        """The project's anomalies, most seen first. `status=None` lists every status."""
        if status is not None and status not in ANOMALY_STATUSES:
            raise Invalid(f"an anomaly's status is one of {list(ANOMALY_STATUSES)}")
        if category is not None and category not in ANOMALY_CATEGORIES:
            raise Invalid(f"an anomaly's category is one of {list(ANOMALY_CATEGORIES)}")
        with self.db.connect() as conn:
            p = self._project_row(conn, project)
            where, args = ["a.project_id = %s"], [p["id"]]
            if status:
                where.append("a.status = %s")
                args.append(status)
            if category:
                where.append("a.category = %s")
                args.append(category)
            if area:
                live = self._live_area_key(conn, area, p["id"])
                where.append("a.area_id = %s")
                args.append(self._resolve_in_project(conn, "area", live, p["id"], f"area {area} does not exist",
                                                     f"area {area} belongs to another project")["id"])
            if exploration_id:
                where.append("a.exploration_id = %s")
                args.append(self._uuid(exploration_id, "exploration id"))
            if session:
                where.append("a.session_id = %s")
                args.append(self._session_row(conn, session, project)["id"])
            rows = conn.execute(SELECT + " where " + " and ".join(where) + " order by a.seen_count desc, a.seq",
                                args).fetchall()
            return [self._anomaly(conn, r) for r in rows]

    # ---- decisions: the user's (main session only, by policy) ----

    def _decide_anomaly(self, conn, row, status: str, note: str | None, bug_id=None) -> Anomaly:
        conn.execute("""update anomalies set status = %s, decision_note = %s, bug_id = %s, decided_by = %s,
                                             decided_at = now() where id = %s""",
                     (status, note, bug_id, self.actor.id, row["id"]))
        return self._anomaly(conn, self._anomaly_row(conn, row["key"]))

    def dismiss_anomaly(self, key: str, note: str) -> Anomaly:
        """Not a problem after all: the user's reason is kept and shown if the same cause is seen again."""
        if not note or not note.strip():
            raise Invalid("dismissing an anomaly needs the user's reason (--note)")
        with self.db.connect() as conn:
            row = self._anomaly_row(conn, key, lock=True)
            if row["status"] != "open":
                raise Invalid(f"{row['key']} is {row['status']}; only an open anomaly is dismissed")
            return self._decide_anomaly(conn, row, "dismissed", note.strip())

    def link_anomaly_bug(self, key: str, bug_key: str) -> Anomaly:
        """The bug drafted (or filed) from this anomaly; the anomaly is settled as `bug`."""
        with self.db.connect() as conn:
            row = self._anomaly_row(conn, key, lock=True)
            if row["status"] == "dismissed":
                raise Invalid(f"{row['key']} is dismissed; reopen it first: assay anomaly reopen {row['key']}")
            bug = self._resolve_in_project(conn, "bug", bug_key, row["project_id"], f"bug {bug_key} does not exist",
                                           f"bug {bug_key} belongs to another project")
            return self._decide_anomaly(conn, row, "bug", row["decision_note"], bug["id"])

    def reopen_anomaly(self, key: str) -> Anomaly:
        """Take a decision back. Refused while the same cause is open again in the same exploration."""
        with self.db.connect() as conn:
            row = self._anomaly_row(conn, key, lock=True)
            if row["status"] == "open":
                raise Invalid(f"{row['key']} is already open")
            twin = conn.execute("""select key from anomalies where project_id = %s and exploration_id = %s
                                   and category = %s and signature = %s and status = 'open'""",
                                (row["project_id"], row["exploration_id"], row["category"],
                                 row["signature"])).fetchone() if row["exploration_id"] else None
            if twin:
                raise Invalid(f"the same cause is open again as {twin['key']}; decide that one instead")
            conn.execute("""update anomalies set status = 'open', decision_note = null, bug_id = null,
                                                 decided_by = null, decided_at = null where id = %s""", (row["id"],))
            return self._anomaly(conn, self._anomaly_row(conn, row["key"]))
