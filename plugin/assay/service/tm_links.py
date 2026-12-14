"""Test-management links: which key in a test-management tool (Xray, TestRail, Allure TestOps, ...) an Assay test, set,
plan or execution was published as, and the history of the test versions published. `tool` is one of the integration
catalog's test_management tool keys (xray-cloud, testrail, allure-testops) or the project's own `test_management.tool`
(a tool outside the catalog); any other name is refused.

A link refers to its item by id (`item_id`, polymorphic by kind), never by key text: a merge renumbers keys, and a
link keyed by text would then name another item. The Assay key is resolved on write (in the project, through
key_aliases like every other key lookup; an unknown key is refused) and read back as the item's current key.
Republishing the same (project, tool, kind, item) updates the one row; a version published again keeps its row and
refreshes its published_at."""
from __future__ import annotations

from assay import integrations
from assay.errors import Invalid, NotFound
from assay.service.base import KIND_TABLE, ServiceBase

TM_KINDS = ("test", "set", "plan", "execution")
# link kind -> key kind (key_aliases.kind, base.KIND_TABLE)
_KEY_KIND = {"test": "test", "set": "test_set", "plan": "test_plan", "execution": "execution"}
# the item's current key, by kind
_KEY_SQL = "(case l.kind " + " ".join(
    f"when '{k}' then (select x.key from {KIND_TABLE[_KEY_KIND[k]]} x where x.id = l.item_id)" for k in TM_KINDS) + " end)"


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
        known = list(integrations.tools("test_management"))
        own = ((self.get_project(project).settings or {}).get("test_management") or {}).get("tool")
        if own and own not in known:
            known.append(own)  # the project's tool outside the catalog, named at setup
        if tool not in known:
            raise Invalid(f"a test-management link's tool is one of {known} (the catalog tools and this project's "
                          f"test_management.tool), not '{tool}'")
        if version is not None:
            if kind != "test":
                raise Invalid("only a test has published versions")
            if isinstance(version, bool) or not isinstance(version, int) or version < 1:
                raise Invalid("a published version is a whole number from 1")
        with self.db.connect() as conn:
            pid = self._project_row(conn, project)["id"]
            what = _KEY_KIND[kind].replace("_", " ")
            item = self._resolve_in_project(conn, _KEY_KIND[kind], assay_key, pid,
                                            f"{what} '{assay_key}' not found in project {project}",
                                            f"{what} {assay_key} belongs to another project, not {project}")
            row = conn.execute("""insert into tm_links (project_id, tool, kind, item_id, tool_key)
                                  values (%s,%s,%s,%s,%s)
                                  on conflict (project_id, tool, kind, item_id)
                                  do update set tool_key = excluded.tool_key, updated_at = now()
                                  returning id""", (pid, tool, kind, item["id"], tool_key)).fetchone()
            if version is not None:
                conn.execute("""insert into tm_link_versions (link_id, version) values (%s,%s)
                                on conflict (link_id, version) do update set published_at = now()""",
                             (row["id"], version))
            return self._tm_link_dicts(conn, self._tm_link_rows(conn, "l.id = %s", (row["id"],)))[0]

    def tm_link_imported(self, project: str, tool: str, assay_key: str, tool_key: str, *, version: int | None,
                         status: str | None, folder: str | None, url: str | None, fingerprint: str,
                         snapshot_source_id: str) -> dict:
        """Record that test `assay_key` is the tool's `tool_key` and what the tool said about it at this sync: its
        status, folder, address and the fingerprint of its text, which corresponds to Assay version `version`.
        A link that exists (published earlier, or imported before) keeps its origin and gets the sync facts.
        One tool key names one test: a key already linked to another test is refused."""
        tool, assay_key, tool_key = (str(v or "").strip() for v in (tool, assay_key, tool_key))
        if not (tool and assay_key and tool_key and fingerprint):
            raise Invalid("an imported link needs a tool, an Assay key, a tool key and a fingerprint")
        with self.db.connect() as conn:
            pid = self._project_row(conn, project)["id"]
            item = self._resolve_in_project(conn, "test", assay_key, pid,
                                            f"test '{assay_key}' not found in project {project}",
                                            f"test {assay_key} belongs to another project, not {project}")
            taken = conn.execute("""select item_id from tm_links where project_id = %s and tool = %s and kind = 'test'
                                    and tool_key = %s""", (pid, tool, tool_key)).fetchone()
            if taken and taken["item_id"] != item["id"]:
                raise Invalid(f"{tool} {tool_key} is already linked to another test in {project}")
            own = conn.execute("""select tool_key from tm_links where project_id = %s and tool = %s and kind = 'test'
                                  and item_id = %s""", (pid, tool, item["id"])).fetchone()
            if own and own["tool_key"] != tool_key:
                raise Invalid(f"{assay_key} is already linked to {tool} {own['tool_key']}; a test links to one "
                              "tool key (assay tm unlink removes a wrong link)")
            if not (isinstance(url, str) and url.lower().startswith(("http://", "https://"))):
                url = None  # only a web address becomes a link
            src = conn.execute("select id, project_id from sources where id = %s",
                               (self._uuid(snapshot_source_id, "source id"),)).fetchone()
            if not src or src["project_id"] != pid:
                raise NotFound(f"snapshot source {snapshot_source_id} does not exist in {project}")
            row = conn.execute(
                """insert into tm_links (project_id, tool, kind, item_id, tool_key, origin, tool_status, tool_folder,
                                         tool_url, tool_fingerprint, synced_version, synced_at, snapshot_source_id)
                   values (%s,%s,'test',%s,%s,'imported',%s,%s,%s,%s,%s,now(),%s)
                   on conflict (project_id, tool, kind, item_id)
                   do update set tool_key = excluded.tool_key, tool_status = excluded.tool_status,
                                 tool_folder = excluded.tool_folder, tool_url = excluded.tool_url,
                                 tool_fingerprint = excluded.tool_fingerprint,
                                 synced_version = excluded.synced_version, synced_at = now(),
                                 snapshot_source_id = excluded.snapshot_source_id, updated_at = now()
                   returning id""",
                (pid, tool, item["id"], tool_key, status, folder, url, fingerprint, version, src["id"])).fetchone()
            return self._tm_link_dicts(conn, self._tm_link_rows(conn, "l.id = %s", (row["id"],)))[0]

    def tm_link_by_tool_key(self, project: str, tool: str, tool_key: str, kind: str = "test") -> dict | None:
        """The link whose tool key this is, or None."""
        with self.db.connect() as conn:
            pid = self._project_row(conn, project)["id"]
            rows = self._tm_link_rows(conn, "l.project_id = %s and l.tool = %s and l.kind = %s and l.tool_key = %s",
                                      (pid, tool, kind, tool_key))
            return self._tm_link_dicts(conn, rows)[0] if rows else None

    def tm_unlink(self, project: str, tool: str, kind: str, assay_key: str) -> dict:
        """Delete the link of `assay_key` to `tool` and its published versions (a wrong link, made by mistake or kept
        by a merge). The key is resolved like tm_link's (an unknown key is refused); no such link is NotFound; an
        archived project refuses (the archive guard). Returns the deleted link."""
        tool, assay_key = (str(v or "").strip() for v in (tool, assay_key))
        if kind not in TM_KINDS:
            raise Invalid(f"a test-management link is for one of {list(TM_KINDS)}, not '{kind}'")
        if not tool or not assay_key:
            raise Invalid("removing a test-management link needs a tool and an Assay key")
        with self.db.connect() as conn:
            pid = self._project_row(conn, project)["id"]
            what = _KEY_KIND[kind].replace("_", " ")
            item = self._resolve_in_project(conn, _KEY_KIND[kind], assay_key, pid,
                                            f"{what} '{assay_key}' not found in project {project}",
                                            f"{what} {assay_key} belongs to another project, not {project}")
            rows = self._tm_link_rows(conn, "l.project_id = %s and l.tool = %s and l.kind = %s and l.item_id = %s",
                                      (pid, tool, kind, item["id"]))
            if not rows:
                raise NotFound(f"{what} {assay_key} has no {tool} link in project {project}")
            gone = self._tm_link_dicts(conn, rows)[0]
            conn.execute("delete from tm_link_versions where link_id = %s", (rows[0]["id"],))
            conn.execute("delete from tm_links where id = %s", (rows[0]["id"],))
            return gone

    def tm_links(self, project: str, tool: str | None = None, kind: str | None = None,
                 assay_key: str | None = None) -> list[dict]:
        """The project's links, oldest first, each with its published `versions`; filtered by what is given. An
        `assay_key` filter names the item (an old key follows its alias); a key that names nothing matches nothing."""
        if kind is not None and kind not in TM_KINDS:
            raise Invalid(f"a test-management link is for one of {list(TM_KINDS)}, not '{kind}'")
        with self.db.connect() as conn:
            pid = self._project_row(conn, project)["id"]
            ids = None
            if assay_key is not None:
                ids = []
                for k in ([kind] if kind else TM_KINDS):
                    try:
                        ids.append(self._resolve_key(conn, _KEY_KIND[k], assay_key.strip(), pid)["id"])
                    except NotFound:
                        pass
            rows = self._tm_link_rows(conn, """l.project_id = %s and (%s::text is null or l.tool = %s)
                                               and (%s::text is null or l.kind = %s)
                                               and (%s::uuid[] is null or l.item_id = any(%s::uuid[]))""",
                                      (pid, tool, tool, kind, kind, ids, ids))
            return self._tm_link_dicts(conn, rows)

    @staticmethod
    def _tm_link_rows(conn, where: str, args: tuple) -> list[dict]:
        """Links with their item's current key as assay_key; a link whose item is gone is not listed."""
        return conn.execute(f"""select * from (select l.*, {_KEY_SQL} as assay_key from tm_links l where {where}) s
                                where s.assay_key is not null order by s.created_at, s.id""", args).fetchall()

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
                 "updated_at": r["updated_at"].isoformat(), "versions": versions.get(r["id"], []),
                 "origin": r["origin"], "tool_status": r["tool_status"], "tool_folder": r["tool_folder"],
                 "tool_url": r["tool_url"], "tool_fingerprint": r["tool_fingerprint"],
                 "synced_version": r["synced_version"],
                 "synced_at": r["synced_at"].isoformat() if r["synced_at"] else None,
                 "snapshot_source_id": str(r["snapshot_source_id"]) if r["snapshot_source_id"] else None}
                for r in rows]
