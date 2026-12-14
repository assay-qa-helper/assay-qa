"""Importing tests from the test-management tool, in two steps that are both code.

`build_plan` reads nothing itself (the caller hands it the tool's tests, read by a reader) and writes nothing but a
snapshot of what the tool said: it works out, per test, whether it is linked already, would be created, or is
skipped, and which statuses and folders still need the user's decision. The skill writes those decisions into the
plan. `apply_plan` then creates the tests, links, approvals and areas from the approved plan.

Rules that keep an import honest:
- the text of a created test comes from the snapshot, never from the plan file, and every plan item is checked
  against its snapshot (its fingerprint), so a plan cannot add or reword a test;
- nothing is imported under a status the user has not mapped, or from a folder not decided;
- a tool key links to one Assay test: running an import again creates nothing twice, and an interrupted one resumes."""
from __future__ import annotations

import json
from datetime import datetime, timezone

from assay.errors import Invalid, NotFound
from assay.models import Step
from assay.tm import settings as tm_settings
from assay.tm.readers import Scope, ToolTest, fingerprint, norm_folder

PLAN_VERSION = 1
SNAPSHOT_BATCH = 50  # tests per snapshot source (a source's text is indexed whole; it must stay small)
SNAPSHOT_MARK = {"written_by": "assay tm import"}  # set only here: the CLI cannot write a snapshot or its metadata
NO_STATUS = "(no status)"                        # the tool has no status for this test
NO_EXPECTED = "(no expected result in the tool)"  # Assay needs both halves of a step; the tool allows one
NO_ACTION = "(no action in the tool)"
NO_TITLE = "(no title in the tool)"
MAX_CANDIDATES = 5


def _clean(text) -> str:
    """The tool's text as Assay can store it: a NUL character cannot be stored and says nothing."""
    return (text or "").replace("\x00", "")


def _norm(text) -> str:
    return " ".join(str(text or "").split()).casefold()


def _steps_key(steps) -> str:
    return "\n".join(f"{_norm(a)}|{_norm(e)}" for a, e in steps)


def _tm(svc, project: str) -> dict:
    tm = (svc.get_project(project).settings or {}).get("test_management") or {}
    if not tm.get("tool") or not tm.get("server"):
        raise Invalid(f"{project} has no test-management tool configured (assay:setup)")
    return tm


def _ancestors(path: str):
    """The folder itself, then each folder above it, nearest first."""
    parts = [p for p in norm_folder(path).split("/") if p]
    for n in range(len(parts), 0, -1):
        yield "/" + "/".join(parts[:n])
    yield "/"


def _snapshot(svc, project: str, tm: dict, tests: list[ToolTest]) -> dict[str, str]:
    """Save what the tool said, in sources of at most SNAPSHOT_BATCH tests; {tool key: source id}."""
    where, total = {}, (len(tests) + SNAPSHOT_BATCH - 1) // SNAPSHOT_BATCH
    for n in range(total):
        chunk = tests[n * SNAPSHOT_BATCH:(n + 1) * SNAPSHOT_BATCH]
        content = json.dumps({"tool": tm["tool"], "project": tm.get("project"), "tests": [t.to_dict() for t in chunk]},
                             ensure_ascii=False, indent=1)
        with svc.db.connect() as conn:  # the same answers as an earlier plan: that snapshot is used again
            same = conn.execute("""select s.id from sources s join projects p on p.id = s.project_id
                                   where p.key = %s and s.kind = 'tm_snapshot' and md5(s.content) = md5(%s)
                                     and s.content = %s and s.metadata->>'written_by' = %s
                                   order by s.created_at limit 1""",
                                (project, content, content, SNAPSHOT_MARK["written_by"])).fetchone()
        sid = same["id"] if same else svc.add_source(
            project, "tm_snapshot", f"{tm['tool']} tests as read for an import ({n + 1}/{total})", content,
            f"{tm['tool']}:{tm.get('project')}", metadata=dict(SNAPSHOT_MARK)).id
        where.update({t.key: str(sid) for t in chunk})
    return where


def build_plan(svc, project: str, scope: Scope, tests: list[ToolTest], way: str = "direct") -> dict:
    tm = _tm(svc, project)
    sync = tm_settings.sync_config({"test_management": tm})
    if sync["direction"] == "to_tool":
        raise Invalid(f"{project} only publishes to the tool (sync direction to_tool); reconfigure sync to import: "
                      "assay tm sync-set direction from_tool")
    tool = tm["tool"]
    links = {link["tool_key"]: link for link in svc.tm_links(project, tool=tool, kind="test")}
    linked_tests = {link["assay_key"] for link in links.values()}
    free = [t for t in svc.list_tests(project) if t.key not in linked_tests]
    by_title, by_steps = {}, {}
    for t in free:
        by_title.setdefault(_norm(t.title), []).append(t.key)
        by_steps.setdefault(_steps_key((s.action, s.expected) for s in t.steps), []).append(t.key)

    items, creating = [], []
    for t in tests:
        item = {"tool_key": t.key, "title": t.title, "status": t.status, "folder": norm_folder(t.folder),
                "fingerprint": fingerprint(t), "action": "create", "reason": None, "link_to": None, "candidates": [],
                "snapshot": None}
        if t.key in links:
            item.update(action="linked", link_to=links[t.key]["assay_key"])
        elif t.kind == "automated":
            item.update(action="skip", reason="automated test")
        elif not t.steps:
            item.update(action="skip", reason="no steps")
        else:
            found = [*by_title.get(_norm(t.title), []),
                     *by_steps.get(_steps_key((s.get("action"), s.get("expected")) for s in t.steps), [])]
            item["candidates"] = list(dict.fromkeys(found))[:MAX_CANDIDATES]
            creating.append(t)
        items.append(item)
    where = _snapshot(svc, project, tm, creating)
    for item in items:
        item["snapshot"] = where.get(item["tool_key"])

    statuses: dict[str, dict] = {}
    folders: dict[str, dict] = {}
    areas = {a.name.casefold(): a.key for a in svc.list_areas(project)}
    for item in (i for i in items if i["action"] == "create"):
        name = item["status"] or NO_STATUS
        group = sync["no_status"] if name == NO_STATUS else sync["statuses"].get(name)
        statuses.setdefault(name, {"count": 0, "group": group, "proposed": None})["count"] += 1
        path = item["folder"]
        if path not in folders:
            decided_at = next((a for a in _ancestors(path) if a in sync["folders"]), None)
            folders[path] = {"count": 0, "area": sync["folders"].get(decided_at) if decided_at else None,
                             "decided": decided_at is not None,
                             "match": None if decided_at else areas.get(path.rsplit("/", 1)[-1].casefold()),
                             "inherited_from": decided_at if decided_at and decided_at != path else None}
        folders[path]["count"] += 1
    counts = {a: sum(1 for i in items if i["action"] == a) for a in ("create", "link", "linked", "skip")}
    return {"version": PLAN_VERSION, "project": project, "tool": tool, "server": tm["server"], "way": way,
            "scope": list(scope.folders) if scope.folders is not None else None,
            "snapshots": sorted(set(where.values())), "built_at": datetime.now(timezone.utc).isoformat(),
            "statuses": statuses, "folders": folders, "items": items, "counts": counts,
            "unmapped_statuses": sorted(n for n, s in statuses.items() if not s["group"]),
            "undecided_folders": sorted(p for p, f in folders.items() if not f["decided"])}


def _step(raw: dict, citation: str) -> Step:
    """An Assay step from the tool's: its words unchanged, its data as a second paragraph of the action. Assay needs
    an action and an expected result; where the tool left one empty, a fixed note says so."""
    action = _clean(raw.get("action")) if _clean(raw.get("action")).strip() else NO_ACTION
    if _clean(raw.get("data")).strip():
        action += f"\n\nData: {_clean(raw['data'])}"
    expected = _clean(raw.get("expected")) if _clean(raw.get("expected")).strip() else NO_EXPECTED
    return Step(action, expected, "imported", citation)


def _mismatch(why: str) -> Invalid:
    return Invalid(f"this plan does not match what the tool returned ({why}); build it again with "
                   "assay tm import --plan", code="plan_does_not_match_snapshot")


def _load_snapshots(svc, plan: dict) -> dict[str, tuple[ToolTest, str]]:
    found = {}
    for sid in plan.get("snapshots") or []:
        try:
            src = svc.get_source(sid)
        except (NotFound, Invalid):
            raise _mismatch(f"snapshot {sid} does not exist") from None
        if (src.kind != "tm_snapshot" or src.project_key != plan.get("project")
                or (src.metadata or {}).get("written_by") != SNAPSHOT_MARK["written_by"]):
            raise _mismatch(f"{sid} is not a snapshot of this project")
        for raw in json.loads(src.content).get("tests") or []:
            found[raw["key"]] = (ToolTest.from_dict(raw), str(src.id))
    return found


def _folder_decision(plan: dict, path: str):
    """(decided, area) for a folder: its own decision in the plan, or the nearest folder above it that has one."""
    for a in _ancestors(path):
        f = (plan.get("folders") or {}).get(a)
        if f and f.get("decided"):
            return True, f.get("area"), a
    return False, None, None


def apply_plan(svc, plan: dict, *, batch: int = 50, progress=None) -> dict:
    """Create what an approved plan says. Everything is checked before the first write."""
    if not isinstance(plan, dict) or plan.get("version") != PLAN_VERSION:
        raise Invalid("this is not an import plan of this Assay version; build it with assay tm import --plan")
    project = plan.get("project")
    try:
        tm = _tm(svc, project)
    except (NotFound, Invalid):
        raise _mismatch(f"project {project} has no such test-management tool") from None
    tool = tm["tool"]
    if tool != plan.get("tool"):
        raise _mismatch(f"the project's tool is {tool}, the plan's is {plan.get('tool')}")
    sync = tm_settings.sync_config({"test_management": tm})
    if not sync["configured"]:
        raise Invalid(f"sync with {tool} is not configured for {project} yet: the user decides the direction and the "
                      "source of truth first (assay tm sync-set direction from_tool, …; skill assay:test-sync)",
                      code="sync_not_configured")
    if sync["direction"] == "to_tool":
        raise Invalid(f"{project} only publishes to the tool (sync direction to_tool); reconfigure sync to import")
    snapshots = _load_snapshots(svc, plan)
    items = plan.get("items") or []
    work = [i for i in items if i.get("action") in ("create", "link")]
    seen: set = set()
    for item in work:
        got = snapshots.get(item.get("tool_key"))
        if not got or got[1] != item.get("snapshot") or fingerprint(got[0]) != item.get("fingerprint"):
            raise _mismatch(f"{item.get('tool_key')} is not what the tool returned")
        if item["tool_key"] in seen:
            raise _mismatch(f"{item['tool_key']} is in the plan twice")
        seen.add(item["tool_key"])
    targets = [i.get("link_to") for i in work if i["action"] == "link"]
    doubled = sorted({k for k in targets if k and targets.count(k) > 1})
    if doubled:
        raise Invalid(f"more than one tool test would be linked to {', '.join(doubled)}: a test links to one tool key")

    # statuses: every test to create has a group the user gave
    groups, unmapped = {}, set()
    for item in (i for i in work if i["action"] == "create"):
        name = snapshots[item["tool_key"]][0].status or NO_STATUS
        group = ((plan.get("statuses") or {}).get(name) or {}).get("group")
        if group is None:
            unmapped.add(name)
        elif group not in tm_settings.SYNC_GROUPS or (name == NO_STATUS and group not in ("ready", "needs_work")):
            raise Invalid(f"status {name} is mapped to '{group}'; a group is one of {list(tm_settings.SYNC_GROUPS)}"
                          " (a test without a status: ready or needs_work)")
        groups[name] = group
    if unmapped:
        raise Invalid(f"no decision yet for the tool status(es) {sorted(unmapped)}: the user maps each to ready, "
                      "needs_work, obsolete or skip before anything is imported", code="unmapped_statuses")

    # folders: every test to create is in a folder with a decision (its own or one above it)
    decisions, undecided = {}, set()
    for item in (i for i in work if i["action"] == "create"):
        path = norm_folder(snapshots[item["tool_key"]][0].folder)
        if groups[snapshots[item["tool_key"]][0].status or NO_STATUS] == "skip" or path in decisions:
            continue
        decided, area, at = _folder_decision(plan, path)
        if not decided:
            undecided.add(path)
        decisions[path] = (area, at)
    if undecided:
        raise Invalid(f"no decision yet for the folder(s) {sorted(undecided)}: an existing area, a new area, or no "
                      "area", code="undecided_folders")
    for area in {a for a, _ in decisions.values() if a and a != "create"}:
        try:
            if svc.get_area(area).project_key != project:
                raise NotFound(area)
        except NotFound:
            raise Invalid(f"area {area} does not exist in {project}") from None

    # links to existing tests: the test is in the project and free, and the tool key is free
    links = {link["tool_key"]: link for link in svc.tm_links(project, tool=tool, kind="test")}
    by_test = {link["assay_key"]: link for link in links.values()}
    for item in (i for i in work if i["action"] == "link"):
        target = item.get("link_to")
        try:
            test = svc.get_test(target) if target else None
        except NotFound:
            test = None
        if not test or test.project_key != project:
            raise Invalid(f"{item['tool_key']}: {target} is not a test of {project}")
        other = by_test.get(test.key)
        if other and other["tool_key"] != item["tool_key"]:
            raise Invalid(f"{test.key} is already linked to {tool} {other['tool_key']}")

    out = {"created": 0, "approved": 0, "drafts": 0, "obsolete": 0, "linked": 0, "already": 0, "skipped": 0,
           "areas_created": [], "batches": 0}
    out["skipped"] = sum(1 for i in items if i.get("action") == "skip")
    out["already"] = sum(1 for i in items if i.get("action") == "linked")

    # areas to create, parents first
    created_areas: dict[str, str] = {}
    by_name = {(a.parent_key, a.name.casefold()): a.key for a in svc.list_areas(project)}

    def area_of(path: str) -> str | None:
        area, at = decisions[path] if path in decisions else _folder_decision(plan, path)[1:]
        if area != "create":
            return area
        if at not in created_areas:
            above = next((a for a in list(_ancestors(at))[1:] if (plan.get("folders") or {}).get(a, {}).get("decided")),
                         None)
            parent = area_of_decided(above) if above else None
            name = at.rsplit("/", 1)[-1] or project
            key = by_name.get((parent, name.casefold()))
            if not key:
                key = svc.create_area(project, name, parent=parent, note=f"created by the import from {tool} folder {at}").key
                out["areas_created"].append(key)
                by_name[(parent, name.casefold())] = key
            created_areas[at] = key
        return created_areas[at]

    def area_of_decided(path: str) -> str | None:
        area = (plan["folders"][path]).get("area")
        if area != "create":
            return area
        decisions.setdefault(path, ("create", path))
        return area_of(path)

    # tests drafted by an earlier, interrupted run that never got their link: {citation: test key}
    with svc.db.connect() as conn:
        orphans = {r["citation"]: r["key"] for r in conn.execute(
            """select t.key, v.steps->0->>'citation' as citation from tests t
               join test_versions v on v.test_id = t.id and v.version = 1 join projects p on p.id = t.project_id
               where p.key = %s and t.origin = 'imported'
                 and not exists (select 1 from tm_links l where l.kind = 'test' and l.item_id = t.id and l.tool = %s)""",
            (project, tool))}
    # by tool key, whichever snapshot they cite: a rebuilt plan has new snapshots
    orphans = {c.split("::", 1)[1]: k for c, k in orphans.items() if c and "::" in c}
    from assay.trackers import keys_for_settings

    tracker_keys = keys_for_settings(svc.get_project(project).settings)

    def story_of(refs) -> str | None:
        for ref in refs or []:
            try:
                if tracker_keys.parse(ref.strip()) == ref.strip():
                    return ref.strip()
            except Exception:  # a key format that raises on free text reads it as no key
                continue
        return None

    def finish(key: str, group: str, status) -> None:
        """What the status group asks for, done only if it is not done yet (a run may have stopped in between)."""
        test = svc.get_test(key)
        if group == "ready" and test.status == "draft" and test.version == 1:
            svc.approve_test_on_import(key, 1, tool, status)
        elif group == "obsolete" and not (test.marks or {}).get("obsolete"):
            svc.mark_obsolete(key)

    for start in range(0, len(work), batch):
        out["batches"] += 1
        for item in work[start:start + batch]:
            test, sid = snapshots[item["tool_key"]]
            fp = item["fingerprint"]
            facts = dict(status=test.status, folder=norm_folder(test.folder), url=test.url, fingerprint=fp,
                         snapshot_source_id=sid)
            group = groups.get(test.status or NO_STATUS)
            if item["tool_key"] in links:  # done by an earlier run
                out["already"] += 1
                continue
            if item["action"] == "link":
                # linked, not compared: no Assay version is claimed to be the tool's text (a later sync compares)
                svc.tm_link_imported(project, tool, svc.get_test(item["link_to"]).key, test.key, version=None, **facts)
                out["linked"] += 1
                continue
            if group == "skip":
                out["skipped"] += 1
                continue
            citation = f"{sid}::{test.key}"
            key = orphans.get(test.key)
            if not key:
                steps = [_step(s, citation) for s in test.steps]
                area = area_of(norm_folder(test.folder))
                title = _clean(test.title)
                key = svc.draft_test(project, title if title.strip() else NO_TITLE, _clean(test.preconditions),
                                     steps, story_ref=story_of(test.story_refs), areas=[area] if area else [],
                                     origin="imported").key
            # The link is written last: a run that stops before it leaves a test without a link, which the next run
            # finds by its tool key and finishes, instead of a linked test that was never approved.
            finish(key, group, test.status)
            svc.tm_link_imported(project, tool, key, test.key, version=1, **facts)
            out["created"] += 1
            out[{"ready": "approved", "obsolete": "obsolete"}.get(group, "drafts")] += 1
        if progress:
            progress(min(start + batch, len(work)), len(work))

    _save_mappings(svc, plan, groups, created_areas)
    return out


def _save_mappings(svc, plan: dict, groups: dict, created_areas: dict) -> None:
    """Remember the user's decisions, so the next import and every sync follow them without asking again."""
    project = svc.get_project(plan["project"])
    settings = json.loads(json.dumps(project.settings))
    tm = settings["test_management"]
    sync = dict(tm.get("sync") or {})  # the user's configuration: only the mappings decided here are added
    statuses = dict(sync.get("statuses") or {})
    for name, group in groups.items():
        if name == NO_STATUS:
            sync["no_status"] = group
        else:
            statuses[name] = group
    folders = dict(sync.get("folders") or {})
    for path, f in (plan.get("folders") or {}).items():
        if f.get("decided") and not f.get("inherited_from"):
            folders[path] = created_areas.get(path) if f.get("area") == "create" else f.get("area")
    sync.update(statuses=statuses, folders=folders,
                scopes=sorted({*(sync.get("scopes") or []), *(plan.get("scope") or ["/"])}))  # None: everything
    if sync.get("no_status") is None:
        sync.pop("no_status", None)
    tm["sync"] = sync
    if settings != project.settings:
        svc.update_project_settings(project.key, project.settings_version, settings)
