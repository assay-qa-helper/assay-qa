"""Xray Cloud through the xray-cloud plugin's server: read tools only.

Shapes (from the plugin's server source):
- `list_folders {projectKey, path}` → {tree: {name, path, testsCount, children: [...]}}
- `get_tests_in_folder {projectKey, path, limit ≤ 100, start}` → {path, total, start, tests: [{key, summary}]}
  (the tests directly inside that folder; a test in no folder is in "/")
- `get_test {projectKey, testKey, detail: true}` → {key, summary, status, testType, labels, description, steps:
  [{action, data, result}], gherkin, …}; a step that calls another test comes back empty there
- `get_test_steps {projectKey, testKey}` → {steps: [{n, action, data, result} | {n, callTestIssueId, calledTest,
  calledSteps: [...]}]}: asked only for tests with an empty step, to write the called test's steps out

A test's status is its Jira status. `description` holds the preconditions (that is where Assay's publisher puts
them). Cucumber and Generic tests are automated; a Manual test without steps has nothing to import."""
from __future__ import annotations

from assay.errors import Invalid
from assay.tm.readers import Reader, Scope, ToolRef, ToolTest, gather, norm_folder

PAGE = 100  # Xray's page size limit
MAX_FOLDER_ROUNDS = 50


def _text(value) -> str:
    return value if isinstance(value, str) else ""


def _step(raw: dict) -> dict:
    return {"action": _text(raw.get("action")), "data": _text(raw.get("data")), "expected": _text(raw.get("result"))}


def _empty(step: dict) -> bool:
    return not (step["action"].strip() or step["data"].strip() or step["expected"].strip())


class XrayCloudReader(Reader):
    tool = "xray-cloud"
    site_url: str | None = None  # the Jira site, for links to a test (the tracker's base_url)

    def _folders(self, client, project: str, scope: Scope) -> list[str]:
        paths: list[str] = []

        def walk(node):
            path = norm_folder(node.get("path"))
            if scope.holds(path) and path not in paths:
                paths.append(path)
            for child in node.get("children") or []:
                walk(child)

        # The server stops after a number of folders and names the ones it did not reach: each is asked for in turn.
        pending, asked = ["/"], set()
        for _ in range(MAX_FOLDER_ROUNDS):
            asked |= set(pending)
            answers = gather(client, [("list_folders", {"projectKey": project, "path": p}) for p in pending])
            following = []
            for answer in answers:
                walk((answer or {}).get("tree") or {"path": "/"})
                if (answer or {}).get("complete") is False:
                    following += [norm_folder(p) for p in answer.get("pendingPaths") or []]
            unreachable = sorted({p for p in following if p in asked and self._within(scope, p)})
            if unreachable:
                raise Invalid(f"the tool did not list the folder(s) {', '.join(unreachable)} completely (too many "
                              "folders, or a rate limit); import a smaller folder, or try again later")
            pending = sorted({p for p in following if p not in asked and self._within(scope, p)})
            if not pending:
                return paths
        raise Invalid("the tool's folder tree is too large to list in one go; import folder by folder")

    @staticmethod
    def _within(scope: Scope, path: str) -> bool:
        """Is this folder in the scope, or above a folder of the scope (so it must be walked to get there)?"""
        if scope.folders is None or scope.holds(path):
            return True
        p = norm_folder(path).rstrip("/") + "/"
        return any(norm_folder(f).startswith(p) for f in scope.folders)

    def _refs(self, client, project: str, scope: Scope) -> list[ToolRef]:
        folders = self._folders(client, project, scope)
        refs, seen, pending = [], set(), [(f, 0) for f in folders]
        while pending:  # one round per page depth: every folder's next page is asked for together
            pages = gather(client, [("get_tests_in_folder", {"projectKey": project, "path": f, "limit": PAGE,
                                                             "start": start}) for f, start in pending])
            following = []
            for (folder, start), page in zip(pending, pages):
                rows = (page or {}).get("tests") or []
                for r in rows:  # a test moved while the pages were read can come back twice: listed once
                    if r.get("key") and r["key"] not in seen:
                        seen.add(r["key"])
                        refs.append(ToolRef(r["key"], folder))
                if rows and start + len(rows) < int((page or {}).get("total") or 0):
                    following.append((folder, start + len(rows)))
            pending = following
        return refs

    def list_scope(self, client, project: str, scope: Scope) -> list[ToolRef]:
        return self._refs(client, project, scope)

    def read_scope(self, client, project: str, scope: Scope) -> list[ToolTest]:
        refs = self._refs(client, project, scope)
        details = gather(client, [("get_test", {"projectKey": project, "testKey": r.key, "detail": True})
                                  for r in refs])
        tests = []
        for ref, d in zip(refs, details):
            d = d or {}
            kind_name = _text(d.get("testType")) or "Manual"
            steps = [_step(s) for s in d.get("steps") or [] if isinstance(s, dict)]
            tests.append(ToolTest(
                key=ref.key, title=_text(d.get("summary")), preconditions=_text(d.get("description")), steps=steps,
                status=_text(d.get("status")) or None, folder=ref.folder,
                labels=[x for x in d.get("labels") or [] if isinstance(x, str)], story_refs=[],
                kind="manual" if kind_name.lower() == "manual" else "automated",
                url=f"{self.site_url.rstrip('/')}/browse/{ref.key}" if self.site_url else None,
                updated_at=_text(d.get("updated")) or None, raw=d))
        calling = [t for t in tests if t.kind == "manual" and any(_empty(s) for s in t.steps)]
        expanded = gather(client, [("get_test_steps", {"projectKey": project, "testKey": t.key}) for t in calling])
        for test, answer in zip(calling, expanded):
            steps = []
            for s in (answer or {}).get("steps") or []:
                if s.get("callTestIssueId"):  # a step that runs another test: its steps, written out
                    steps += [_step(c) for c in s.get("calledSteps") or []]
                else:
                    steps.append(_step(s))
            test.steps = [s for s in steps if not _empty(s)]
            test.raw = {**test.raw, "steps_expanded": (answer or {}).get("steps")}
        for test in tests:
            if test.kind == "manual" and not test.steps:
                test.kind = "unknown"
        return tests
