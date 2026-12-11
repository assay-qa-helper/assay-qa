"""Test-management links: which key in a test-management tool (Xray, TestRail, Allure TestOps, ...) an Assay test, set,
plan or execution was published as, and the history of the test versions published. `tool` is the integration
catalog's tool name, stored as given. Republishing the same (project, tool, kind, assay_key) updates the one row; a
version published again keeps its row and refreshes its published_at."""
from __future__ import annotations

from assay.errors import Invalid
from assay.service.base import ServiceBase

TM_KINDS = ("test", "set", "plan", "execution")


class TmLinksMixin(ServiceBase):
    def tm_link(self, project: str, tool: str, kind: str, assay_key: str, tool_key: str,
                version: int | None = None) -> dict:
        """Record that `assay_key` was published to `tool` as `tool_key` (an upsert); with `version` (tests only),
        also record that test version as published. Returns the link with its versions."""
        tool, assay_key, tool_key = (str(v or "").strip() for v in (tool, assay_key, tool_key))
        if kind not in TM_KINDS:
            raise Invalid(f"a test-management link is for one of {list(TM_KINDS)}, not '{kind}'")
        for value, what in ((tool, "tool"), (assay_key, "Assay key"), (tool_key, "tool key")):
            if not value:
                raise Invalid(f"a test-management link needs a {what}")
        if version is not None:
            if kind != "test":
                raise Invalid("only a test has published versions")
            if isinstance(version, bool) or not isinstance(version, int) or version < 1:
                raise Invalid("a published version is a whole number from 1")
        with self.db.connect() as conn:
            pid = self._project_row(conn, project)["id"]
            row = conn.execute("""insert into tm_links (project_id, tool, kind, assay_key, tool_key)
                                  values (%s,%s,%s,%s,%s)
                                  on conflict (project_id, tool, kind, assay_key)
                                  do update set tool_key = excluded.tool_key, updated_at = now()
                                  returning *""", (pid, tool, kind, assay_key, tool_key)).fetchone()
            if version is not None:
                conn.execute("""insert into tm_link_versions (link_id, version) values (%s,%s)
                                on conflict (link_id, version) do update set published_at = now()""",
                             (row["id"], version))
            return self._tm_link_dicts(conn, [row])[0]

    def tm_links(self, project: str, tool: str | None = None, kind: str | None = None,
                 assay_key: str | None = None) -> list[dict]:
        """The project's links, oldest first, each with its published `versions`; filtered by what is given."""
        if kind is not None and kind not in TM_KINDS:
            raise Invalid(f"a test-management link is for one of {list(TM_KINDS)}, not '{kind}'")
        with self.db.connect() as conn:
            pid = self._project_row(conn, project)["id"]
            rows = conn.execute("""select * from tm_links where project_id = %s
                                   and (%s::text is null or tool = %s) and (%s::text is null or kind = %s)
                                   and (%s::text is null or assay_key = %s) order by created_at, id""",
                                (pid, tool, tool, kind, kind, assay_key, assay_key)).fetchall()
            return self._tm_link_dicts(conn, rows)

    @staticmethod
    def _tm_link_dicts(conn, rows) -> list[dict]:
        versions: dict = {}
        if rows:
            for v in conn.execute("""select link_id, version, published_at from tm_link_versions
                                     where link_id = any(%s) order by version""", ([r["id"] for r in rows],)):
                versions.setdefault(v["link_id"], []).append(
                    {"version": v["version"], "published_at": v["published_at"].isoformat()})
        return [{"id": str(r["id"]), "tool": r["tool"], "kind": r["kind"], "assay_key": r["assay_key"],
                 "tool_key": r["tool_key"], "created_at": r["created_at"].isoformat(),
                 "updated_at": r["updated_at"].isoformat(), "versions": versions.get(r["id"], [])} for r in rows]
