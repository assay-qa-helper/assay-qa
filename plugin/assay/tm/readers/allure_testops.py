"""Allure TestOps through lucius-mcp: read tools only.

Shapes (as the server answered on 2026-12-14; it answers with structured content, asked for as JSON):
- `list_test_cases {page (from 0), size, project_id}` → {total, page, size, total_pages, items: [{id, name, status,
  url, tags}]}
- `get_test_case_details {test_case_id, project_id, depth}` → {id, name, status, description, precondition, tags,
  steps: [{index, action, expected, steps?: [...]}], steps_source, url}
- `list_test_suites {project_id}` → {tree: {id, name}, items: [{id, name, children?: [...]}], total}
- `get_test_suite_contents {suite_id, project_id}` → {suite_id, tree_id, test_case_ids: [...]}

A test's folder is the path of the suite it is in (the deepest one when it is in several); a test in no suite is in
"/". Its status is its workflow status (Draft, Active, Outdated, …). Nested steps are written out in order."""
from __future__ import annotations

from assay.tm.readers import Reader, Scope, ToolRef, ToolTest, gather

PAGE = 100
STEP_DEPTH = 50
JSON = {"output_format": "json"}


def _text(value) -> str:
    return value if isinstance(value, str) else ""


def _flatten(steps) -> list[dict]:
    out = []
    for s in steps or []:
        if not isinstance(s, dict):
            continue
        out.append({"action": _text(s.get("action")), "data": "", "expected": _text(s.get("expected"))})
        out += _flatten(s.get("steps") or s.get("children"))
    return out


class AllureTestOpsReader(Reader):
    tool = "allure-testops"

    @staticmethod
    def _project(project: str) -> dict:
        return {"project_id": int(project)} if str(project or "").strip().isdigit() else {}

    def _listing_and_tree(self, client, project: str) -> tuple[list[dict], dict]:
        """The first page of tests and the suite tree are asked for together (one round fewer when carried)."""
        base = {**self._project(project), **JSON, "size": PAGE}
        first, tree = gather(client, [("list_test_cases", {**base, "page": 0}),
                                      ("list_test_suites", {**self._project(project), **JSON})])
        items = list((first or {}).get("items") or [])
        pages = int((first or {}).get("total_pages") or 1)
        rest = gather(client, [("list_test_cases", {**base, "page": n}) for n in range(1, pages)])
        for page in rest:
            items += (page or {}).get("items") or []
        seen, out = set(), []
        for item in items:  # a test that moved between pages while they were read is listed once
            if item.get("id") is not None and item["id"] not in seen:
                seen.add(item["id"])
                out.append(item)
        return out, tree or {}

    def _folders(self, client, project: str, tree: dict) -> dict[int, str]:
        """{test case id: folder}: the path of the deepest suite the test is in."""
        suites: list[tuple[int, str]] = []

        def walk(nodes, above):
            for n in nodes or []:
                if isinstance(n, dict) and n.get("id") is not None:
                    path = f"{above}/{_text(n.get('name')) or n['id']}"
                    suites.append((n["id"], path))
                    walk(n.get("children") or n.get("suites"), path)

        walk((tree or {}).get("items"), "")
        contents = gather(client, [("get_test_suite_contents", {"suite_id": sid, **self._project(project), **JSON})
                                   for sid, _ in suites])
        folders: dict[int, str] = {}
        for (_, path), content in zip(suites, contents):
            for case_id in (content or {}).get("test_case_ids") or []:
                if path.count("/") >= folders.get(case_id, "").count("/"):
                    folders[case_id] = path
        return folders

    def _refs(self, client, project: str, scope: Scope) -> list[tuple[dict, str]]:
        listing, tree = self._listing_and_tree(client, project)
        folders = self._folders(client, project, tree)
        return [(item, folders.get(item["id"], "/")) for item in listing if scope.holds(folders.get(item["id"], "/"))]

    def list_scope(self, client, project: str, scope: Scope) -> list[ToolRef]:
        return [ToolRef(str(item["id"]), folder) for item, folder in self._refs(client, project, scope)]

    def read_scope(self, client, project: str, scope: Scope) -> list[ToolTest]:
        refs = self._refs(client, project, scope)
        details = gather(client, [("get_test_case_details", {"test_case_id": item["id"], **self._project(project),
                                                             **JSON, "depth": STEP_DEPTH}) for item, _ in refs])
        out = []
        for (item, folder), d in zip(refs, details):
            d = d or {}
            steps = _flatten(d.get("steps"))
            out.append(ToolTest(
                key=str(item["id"]), title=_text(d.get("name")) or _text(item.get("name")),
                preconditions=_text(d.get("precondition")), steps=steps,
                status=_text(d.get("status")) or _text(item.get("status")) or None, folder=folder,
                labels=[t for t in d.get("tags") or item.get("tags") or [] if isinstance(t, str)], story_refs=[],
                kind="manual" if steps else "unknown", url=_text(d.get("url")) or _text(item.get("url")) or None,
                updated_at=None, raw=d))
        return out
