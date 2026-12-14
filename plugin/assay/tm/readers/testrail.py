"""TestRail through the uarlouski testrail-mcp-server: read tools only.

Shapes (as the server answered on 2026-12-14):
- `query_project {payload:{action:"one", project_id}}` → {project:{id, name, suite_mode}}
- `query_suite {payload:{action:"many", project_id}}` → {suites:[{id, name, url, …}]}
- `query_section {payload:{action:"many", project_id[, suite_id]}}` → {sections:[{id, name, suite_id}]} (no parent);
  `{action:"one", section_id, project_id, include_child:true}` → {section:{…, children:[{id, name, parent_id, children}]}}
- `get_cases {project_id[, suite_id], fields:[…]}` → {cases:[{id, title, suite_id, + the fields asked for}]}

A case's folder is its section path ("/Shop/Checkout"), under the suite's name when the project has several suites.
TestRail has no status for a case unless the team added a custom field, so `status` is None."""
from __future__ import annotations

import re
from datetime import datetime, timezone

from assay.tm.readers import Reader, Scope, ToolRef, ToolTest, gather

FIELDS = ["section_id", "updated_on", "template_id", "type_id", "refs", "labels", "custom_preconds",
          "custom_steps_separated", "custom_steps", "custom_expected", "custom_case_is_automated",
          "custom_testrail_bdd_scenario"]
LIST_FIELDS = ["section_id", "updated_on"]


def _iso(unix) -> str | None:
    try:
        return datetime.fromtimestamp(int(unix), tz=timezone.utc).isoformat()
    except (TypeError, ValueError, OSError):
        return None


def _text(value) -> str:
    return value if isinstance(value, str) else ""


class TestRailReader(Reader):
    __test__ = False  # not a pytest class
    tool = "testrail"

    def _suites(self, client, project_id: int) -> list[dict | None]:
        """The suites to read: [None] for a single-suite project (no suite id is passed)."""
        project, suites = gather(client, [
            ("query_project", {"payload": {"action": "one", "project_id": project_id}}),
            ("query_suite", {"payload": {"action": "many", "project_id": project_id}})])
        mode = ((project or {}).get("project") or {}).get("suite_mode")
        found = (suites or {}).get("suites") or []
        self._case_url = None
        if found and found[0].get("url"):
            self._case_url = re.sub(r"suites/view/\d+.*$", "cases/view/", found[0]["url"])
        return found if mode in (2, 3) and found else [None]

    def _paths(self, client, project_id: int, suite: dict | None) -> dict[int, str]:
        """{section id: path}. The flat list has no parents, so each section is asked for with its children (all in
        one round, so the carried way needs one round for them)."""
        base = {"action": "many", "project_id": project_id, **({"suite_id": suite["id"]} if suite else {})}
        flat, = gather(client, [("query_section", {"payload": base})])
        sections = (flat or {}).get("sections") or []
        names, parent = {s["id"]: s["name"] for s in sections}, {}

        def walk(node):
            for child in node.get("children") or []:
                names[child["id"]], parent[child["id"]] = child["name"], node["id"]
                walk(child)

        trees = gather(client, [("query_section", {"payload": {"action": "one", "section_id": s["id"],
                                                               "project_id": project_id, "include_child": True}})
                                for s in sections])
        for tree in trees:
            walk((tree or {}).get("section") or {})
        prefix = f"/{suite['name']}" if suite else ""

        def path(sid, seen=()):
            if sid in seen or sid not in names:  # a loop or an unknown parent: stop there
                return ""
            return path(parent[sid], (*seen, sid)) + "/" + names[sid] if sid in parent else "/" + names[sid]

        return {sid: prefix + path(sid) for sid in names}

    def _cases(self, client, project: str, fields: list[str]):
        project_id = int(project)
        for suite in self._suites(client, project_id):
            paths = self._paths(client, project_id, suite)
            args = {"project_id": project_id, **({"suite_id": suite["id"]} if suite else {}), "fields": fields}
            answer, = gather(client, [("get_cases", args)])
            for case in (answer or {}).get("cases") or []:
                yield case, paths.get(case.get("section_id"), "/")

    def list_scope(self, client, project: str, scope: Scope) -> list[ToolRef]:
        return [ToolRef(f"C{c['id']}", folder, _iso(c.get("updated_on")))
                for c, folder in self._cases(client, project, LIST_FIELDS) if scope.holds(folder)]

    def read_scope(self, client, project: str, scope: Scope) -> list[ToolTest]:
        out = []
        for case, folder in self._cases(client, project, FIELDS):
            if not scope.holds(folder):
                continue
            steps = [{"action": _text(s.get("content")), "data": _text(s.get("additional_info")),
                      "expected": _text(s.get("expected"))}
                     for s in case.get("custom_steps_separated") or [] if isinstance(s, dict)]
            if not steps and _text(case.get("custom_steps")).strip():  # the one-text template: one step
                steps = [{"action": case["custom_steps"], "data": "", "expected": _text(case.get("custom_expected"))}]
            kind = "manual"
            if not steps:
                kind = "automated" if case.get("custom_testrail_bdd_scenario") else "unknown"
            out.append(ToolTest(
                key=f"C{case['id']}", title=_text(case.get("title")), preconditions=_text(case.get("custom_preconds")),
                steps=steps, status=None, folder=folder,
                labels=[label.get("title") for label in case.get("labels") or [] if isinstance(label, dict)],
                story_refs=[r.strip() for r in _text(case.get("refs")).split(",") if r.strip()], kind=kind,
                url=f"{self._case_url}{case['id']}" if self._case_url else None,
                updated_at=_iso(case.get("updated_on")), raw=case))
        return out
