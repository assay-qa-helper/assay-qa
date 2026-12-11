"""Credential aliases: metadata in the database, values only in the local secrets provider."""
from __future__ import annotations

import re

import psycopg

from assay import secrets
from assay.errors import Conflict, Invalid, NotFound
from assay.models import Credential
from assay.service.base import ServiceBase

DEFAULT_FIELDS = {
    "login": ["username", "password"],
    "login_totp": ["username", "password", "totp"],  # totp: the authenticator app's base32 secret
    "api_token": ["token"],
    "api_key": ["key"],
    "oauth_client": ["client_id", "client_secret"],
    "other": ["value"],
}
ALIAS_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
FIELD_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")


def _credential(r, project_key: str, prov) -> Credential:
    return Credential(project_key, r["alias"], r["type"], r["description"], r["purpose"], list(r["fields"]),
                      r["created_by_name"], r["created_at"],
                      {f: prov.get(f"{r['alias']}.{f}") is not None for f in r["fields"]})


class CredentialsMixin(ServiceBase):
    def add_credential(self, project: str, alias: str, type: str, description: str = "", purpose: str = "",
                       fields: list[str] | None = None) -> Credential:
        if not ALIAS_RE.match(alias or ""):
            raise Invalid("credential alias must be letters, digits, '_' or '-' (no '.'), up to 64 characters")
        if type not in DEFAULT_FIELDS:
            raise Invalid(f"credential type must be one of {list(DEFAULT_FIELDS)}")
        fields = list(fields) if fields else list(DEFAULT_FIELDS[type])
        for f in fields:
            if not FIELD_RE.match(f):
                raise Invalid(f"credential field '{f}' must match [a-z][a-z0-9_]{{0,31}}")
        if len(set(fields)) != len(fields):
            raise Invalid("credential fields must be distinct")
        description, purpose = description or "", purpose or ""
        for value in secrets.known_values():
            if value in description or value in purpose:
                raise Invalid("the description or purpose contains a stored secret value")
        with self.db.connect() as conn:
            p = self._project_row(conn, project)
            try:
                with conn.transaction():
                    conn.execute("""insert into credentials (project_id, alias, type, description, purpose, fields,
                                                             created_by)
                                    values (%s,%s,%s,%s,%s,%s,%s)""",
                                 (p["id"], alias, type, description, purpose, fields, self.actor.id))
            except psycopg.errors.UniqueViolation:
                raise Conflict(f"credential '{alias}' already exists in {project}") from None
        return next(c for c in self.list_credentials(project) if c.alias == alias)

    def list_credentials(self, project: str) -> list[Credential]:
        prov = secrets.provider()
        with self.db.connect() as conn:
            p = self._project_row(conn, project)
            rows = conn.execute("""select c.*, u.name as created_by_name from credentials c
                                   join users u on u.id = c.created_by where c.project_id = %s
                                   order by c.alias""", (p["id"],)).fetchall()
        return [_credential(r, project, prov) for r in rows]

    def remove_credential(self, project: str, alias: str) -> None:
        with self.db.connect() as conn:
            p = self._project_row(conn, project)
            if not conn.execute("delete from credentials where project_id = %s and alias = %s",
                                (p["id"], alias)).rowcount:
                raise NotFound(f"no credential '{alias}' in {project}")

    def missing_credentials(self, session_ref: str, project: str | None = None) -> list[str]:
        """Aliases named by missing_prerequisite steps of this session's runs that are still not set here."""

        prov = secrets.provider()
        with self.db.connect() as conn:
            s = self._session_row(conn, session_ref, project)
            aliases = [r["credential_alias"] for r in conn.execute(
                """select distinct rs.credential_alias from run_steps rs join runs r on r.id = rs.run_id
                   where r.session_id = %s and rs.status = 'missing_prerequisite'
                     and rs.credential_alias is not null order by 1""", (s["id"],))]
            fields = {r["alias"]: list(r["fields"]) for r in conn.execute(
                "select alias, fields from credentials where project_id = %s and alias = any(%s)",
                (s["project_id"], aliases))}
        missing = []
        for alias in aliases:
            if alias in fields:
                done = all(prov.get(f"{alias}.{f}") is not None for f in fields[alias])
            else:  # not registered: set when the plain alias is stored, or every field of a login is
                done = prov.get(alias) is not None or all(
                    prov.get(f"{alias}.{f}") is not None for f in DEFAULT_FIELDS["login"])
            if not done:
                missing.append(alias)
        return missing
