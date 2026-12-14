"""The local UI's JSON API: routes mapped onto the UI queries and the service.

Every write goes through `Service`, so every rule the CLI enforces holds here too. Nothing here runs tests, starts or
finishes executions, or approves executions: the UI never runs anything. Authentication (session cookie, Host,
Origin, X-Assay) is the server's job and happens before any route here is reached.
"""
from __future__ import annotations

import io
import re
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs

from assay import export_md
from assay.errors import Invalid, NotApproved, NotFound, QAError
from assay.models import _plain
from assay.service.knowledge import UI_APPROVAL_NOTE  # noqa: F401
from assay.service.sessions import STATUSES
from assay.ui import queries

STATUS_BY_CODE = {"invalid": 400, "not_found": 404, "conflict": 409, "not_approved": 403, "unavailable": 503}
MARKS = ("obsolete", "restore", "needs_change", "clear_needs_change")

KEY = r"([A-Za-z0-9][A-Za-z0-9_-]*)"
ID = r"([0-9A-Fa-f-]{32,36})"


@dataclass
class File:
    """A file response (evidence), sent as bytes with its stored media type."""
    path: Path | None
    media_type: str
    page_html: bool = False
    body: bytes | None = None      # a generated file (an export): sent instead of reading `path`
    filename: str | None = None    # the name a download is saved as


def http_status(exc: QAError) -> int:
    return STATUS_BY_CODE.get(exc.code, 400)


# ---- request values ----

def _one(query: dict, name: str) -> str | None:
    vals = query.get(name)
    if not vals:
        return None
    return vals[0] if vals[0] != "" else None


def _opt_int(query: dict, name: str) -> int | None:
    raw = _one(query, name)
    if raw is None:
        return None
    if not raw.isdigit():
        raise Invalid(f"{name} must be a whole number")
    return int(raw)


def _int_param(query: dict, name: str, default: int) -> int:
    raw = _one(query, name)
    if raw is None:
        return default
    if not re.fullmatch(r"\d{1,9}", raw):
        raise Invalid(f"{name} must be a whole number")
    return int(raw)


def _text(body: dict, name: str, required: bool = True) -> str | None:
    v = body.get(name)
    if v is None and not required:
        return None
    if not isinstance(v, str) or (required and not v.strip()):
        raise Invalid(f"{name} must be {'non-empty ' if required else ''}text")
    return v


def _int(body: dict, name: str) -> int:
    v = body.get(name)
    if isinstance(v, bool) or not isinstance(v, int):
        raise Invalid(f"{name} must be a whole number")
    return v


def _bool(body: dict, name: str, default: bool = False) -> bool:
    v = body.get(name, default)
    if not isinstance(v, bool):
        raise Invalid(f"{name} must be true or false")
    return v


def _flag(query: dict, name: str) -> bool:
    raw = _one(query, name)
    if raw is None or raw in ("false", "0"):
        return False
    if raw in ("true", "1"):
        return True
    raise Invalid(f"{name} must be true or false")


def _filters(query: dict) -> dict:
    return {k: _one(query, k) for k in ("status", "marks", "last")} | {"q": _one(query, "q") or ""}


# ---- reads ----

def _tm_links(svc, project: str, kind: str, key: str) -> list[dict]:
    """Where an item was published: tool, the tool's key and (tests) the newest version the tool holds."""
    links = svc.tm_links(project, kind=kind, assay_key=key)
    return sorted(({"tool": l["tool"], "tool_key": l["tool_key"],
                    "published_version": max((v["version"] for v in l.get("versions") or ()), default=None),
                    # how the link came about and what the tool said at the last sync (None: not synced yet)
                    "origin": l.get("origin") or "published", "tool_status": l.get("tool_status"),
                    "tool_folder": l.get("tool_folder"), "tool_url": l.get("tool_url"),
                    "synced_at": l.get("synced_at"), "synced_version": l.get("synced_version")}
                   for l in links), key=lambda l: (l["tool"], l["tool_key"]))


def _test_detail(svc, key: str) -> dict:
    with svc.db.connect() as conn:
        redirect = queries.alias_redirect(conn, "test", key)
    if redirect:  # an old key: the page follows to the test's new key
        return redirect
    latest = svc.get_test(key)
    versions = [{"version": v.version, "status": v.status} for v in svc.test_history(key)]
    with svc.db.connect() as conn:
        tid = queries.resolve_key(conn, "test", key)["id"]
        sets = queries._memberships(conn, "test_set_members", "set_id", "test_id", "test_sets", [tid]).get(tid, [])
        plans = queries._memberships(conn, "test_plan_entries", "plan_id", "ref_id", "test_plans", [tid]).get(tid, [])
        areas = svc._areas_of(conn, tid)
        area_changes = svc._area_changes(conn, tid)
        knowledge = conn.execute("""select r.id, r.item_id, r.version, r.title, r.body, r.status, i.type
                                    from knowledge_revisions r join knowledge_items i on i.id = r.item_id
                                    where r.id = any(%s) order by r.title""",
                                 (list(latest.knowledge_revision_ids),)).fetchall()
    test = latest.to_dict()
    test["open_marks"] = queries.mark_badges(svc, "test", test.get("open_marks") or [])
    return {"test": test, "test_id": str(tid), "versions": sorted(versions, key=lambda v: v["version"]),
            "sets": sets, "plans": plans, "tm_links": _tm_links(svc, latest.project_key, "test", latest.key),
            "marks": test.get("marks"), "areas": areas, "area_changes": area_changes,
            "knowledge": [_plain(dict(k)) for k in knowledge]}


def _summary(svc, key: str) -> dict:
    summary = queries.project_summary(svc, key)
    project = svc.get_project(key)
    envs = (project.settings or {}).get("environments") or {}
    return {"summary": summary, "project": {"key": project.key, "name": project.name,
                                                      "archived_at": _plain(project.archived_at),
                                                      "archive_note": project.archive_note},
            "environments": sorted(envs) if isinstance(envs, dict) else []}


def _plan(svc, key: str) -> dict:
    """The plan, its tests (with when each was added), where it stands, and its rounds; each round lists its reruns
    (sub-executions)."""
    plan = svc.get_plan(key)  # an old key resolves to the plan's new one
    history = _plain(svc.plan_history(plan.key))
    with svc.db.connect() as conn:
        pid = queries.resolve_key(conn, "test_plan", plan.key, svc._project_row(conn, plan.project_key)["id"])
        added = {r["key"]: r["added_at"] for r in conn.execute(
            """select t.key, e.added_at from test_plan_entries e join tests t on t.id = e.ref_id
               where e.plan_id = %s""", (pid["id"],))}
        rows = conn.execute("""select pe.key as parent, e.key from executions e
                               join executions pe on pe.id = e.parent_execution_id
                               where pe.key = any(%s) and pe.project_id = %s order by e.created_at, e.seq""",
                            ([r["execution"] for r in history], pid["project_id"])).fetchall()
    reruns: dict[str, list[str]] = {}
    for r in rows:
        reruns.setdefault(r["parent"], []).append(r["key"])
    for r in history:
        r["reruns"] = reruns.get(r["execution"], [])
    return {"plan": plan.to_dict(), "tests": svc.plan_tests(plan.key), "standing": svc.plan_standing(plan.key),
            "history": history, "added": _plain(added)}


def _execution(svc, key: str) -> dict:
    """An execution, its reruns (for a top-level one), each test's latest title, and the evidence list of every run in
    them, by run id (labels and media types only: the page fetches each file by its evidence id)."""
    execution = svc.get_execution(key)
    reruns = [svc.get_execution(k) for k in execution.sub_keys]
    run_ids = [r for e in (execution, *reruns) for i in e.items for r in i.run_ids]
    with svc.db.connect() as conn:
        rows = conn.execute("""select id, run_id, label, media_type, size_bytes from evidence
                               where run_id = any(%s::uuid[]) order by created_at, id""", (run_ids,)).fetchall()
        titles = {r["key"]: r["title"] for r in conn.execute(
            """select distinct on (v.test_id) t.key, v.title from test_versions v join tests t on t.id = v.test_id
               where t.key = any(%s) and t.project_id = (select id from projects where key = %s)
               order by v.test_id, v.version desc""",
            (list({i.test_key for i in execution.items}), execution.project_key))}
        bugs = queries._bugs_by_run(conn, run_ids)
        summaries = queries.run_summaries(svc, conn, run_ids)
    evidence: dict[str, list[dict]] = {}
    for r in rows:
        evidence.setdefault(str(r["run_id"]), []).append(_plain({k: r[k] for k in ("id", "label", "media_type",
                                                                                   "size_bytes")}))
    return {"execution": execution.to_dict(), "reruns": [e.to_dict() for e in reruns], "titles": titles,
            "evidence": evidence, "bugs": bugs, "run_summaries": summaries,
            "tm_links": _tm_links(svc, execution.project_key, "execution", execution.key)}


def _search(svc, project, q):
    return queries.search_tests(svc, project, group=_one(q, "group") or "area", group_key=_one(q, "group_key"),
                                page=_int_param(q, "page", 1), size=_int_param(q, "size", 50),
                                include_sub_areas=_flag(q, "include_sub_areas"), **_filters(q))


def _page_html_view(svc, evidence_id: str) -> File:
    """Saved page HTML for the sandboxed view. Any other evidence is refused: it is never served as HTML."""
    path, media = svc.evidence_file(evidence_id)
    with svc.db.connect() as conn:
        row = conn.execute("select kind, media_type from evidence where id = %s", (evidence_id,)).fetchone()
    if not row or not (row["kind"] == "page_html" or (row["kind"] is None and row["media_type"] == "text/html")):
        raise NotFound("not page HTML")
    return File(path, media, page_html=True)


def _export(svc, kind: str, ref: str, version: int | None) -> File:
    """A Markdown export as a download: one file, or a session as a zip. Secrets are masked before it leaves."""
    files, _ = export_md.render_masked(svc, kind, ref, version)
    if len(files) == 1:
        [(name, text)] = files.items()
        return File(None, "text/markdown; charset=utf-8", body=text.encode("utf-8"), filename=name)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, text in files.items():
            zf.writestr(name, text)
    return File(None, "application/zip", body=buf.getvalue(), filename=f"{ref}.zip")


DEFAULT_SESSION_STATUSES = "Ongoing,Waiting,Running"


def _sessions(svc, project: str, q: dict) -> dict:
    statuses = [s.strip() for s in (_one(q, "status") or DEFAULT_SESSION_STATUSES).split(",") if s.strip()]
    bad = [s for s in statuses if s.lower() not in {x.lower() for x in STATUSES}]
    if bad:
        raise Invalid(f"status must be some of {list(STATUSES)}")
    rows = svc.list_sessions(project, days=_int_param(q, "days", 90), statuses=statuses,
                             subject_kind=_one(q, "kind"), person=_one(q, "person"))
    with svc.db.connect() as conn:
        now = queries.sessions_now(conn, [s.id for s in rows])  # one batch, not one lookup per session
    return {"sessions": [{"key": s.key, "subject_kind": s.subject_kind, "subject_ref": s.subject_ref, "title": s.title,
                          "display_status": s.display_status, "waiting": s.waiting, "running_agents": s.running_agents,
                          "now": _plain(now[s.id]),
                          "created_by": s.created_by, "last_activity": _plain(s.updated_at)} for s in rows]}


def _db_report(svc) -> dict:
    from assay import config, dbswitch

    return dbswitch.ui_report(config.load(), svc.db)


def _db_status(svc) -> dict:
    """The database this UI is reading: mode, URL (redacted) and figures all from its own connection."""
    from assay import config, dbswitch

    return dbswitch.status(config.load(), svc.db)


GET_ROUTES: list[tuple[str, Callable[..., Any]]] = [
    (r"/api/projects", lambda svc, q: {"projects": queries.projects_overview(svc, _flag(q, "archived")),
                                       "archived_count": len(svc.list_projects(True)) - len(svc.list_projects()),
                                       "user": svc.actor.name}),
    (rf"/api/marks/{ID}", lambda svc, q, i: queries.pair_mark_view(svc, i)),
    (r"/api/db", lambda svc, q: _db_status(svc)),
    (r"/api/db/report", lambda svc, q: _db_report(svc)),
    (rf"/api/p/{KEY}/summary", lambda svc, q, p: _summary(svc, p)),
    (rf"/api/p/{KEY}/tests", lambda svc, q, p: _search(svc, p, q)),
    (rf"/api/p/{KEY}/groups", lambda svc, q, p: {"groups": queries.group_counts(
        svc, p, group=_one(q, "group") or "area", **_filters(q))}),
    (rf"/api/tests/{KEY}", lambda svc, q, t: _test_detail(svc, t)),
    (rf"/api/tests/{KEY}/versions/(\d{{1,9}})", lambda svc, q, t, n: {"test": svc.get_test(t, int(n)).to_dict()}),
    (rf"/api/tests/{KEY}/executions", lambda svc, q, t: {"executions": _plain(svc.test_executions(t))}),
    (rf"/api/tests/{KEY}/trial-runs", lambda svc, q, t: queries.trial_runs(svc, svc.get_test(t).project_key, t)),
    (rf"/api/p/{KEY}/trial-rounds", lambda svc, q, p: queries.trial_rounds(svc, p)),
    (rf"/api/p/{KEY}/trial-rounds/{KEY}", lambda svc, q, p, r: queries.trial_round(svc, p, r)),
    (rf"/api/p/{KEY}/sets", lambda svc, q, p: {"sets": [s.to_dict() for s in svc.list_sets(p)]}),
    (rf"/api/p/{KEY}/sets/suggested", lambda svc, q, p: {"suggestions": svc.suggest_sets(p)}),
    (rf"/api/sets/{KEY}", queries.following_alias("test_set", lambda svc, s: {"set": svc.get_set(s).to_dict()})),
    (rf"/api/p/{KEY}/plans", lambda svc, q, p: {"plans": [x.to_dict() for x in svc.list_plans(p)]}),
    (rf"/api/plans/{KEY}", queries.following_alias("test_plan", _plan)),
    (rf"/api/p/{KEY}/executions", lambda svc, q, p: {"executions": [e.to_dict() for e in svc.list_executions(
        p, _one(q, "plan"), _one(q, "status"))]}),
    (rf"/api/executions/{KEY}", lambda svc, q, e: _execution(svc, e)),
    (rf"/api/runs/{ID}", lambda svc, q, r: queries.run_page(svc, r)),
    (rf"/api/evidence/{ID}", lambda svc, q, e: File(*svc.evidence_file(e))),
    (rf"/api/evidence/{ID}/view", lambda svc, q, e: _page_html_view(svc, e)),
    (rf"/api/p/{KEY}/approvals", lambda svc, q, p: queries.approvals(svc, p)),
    (rf"/api/p/{KEY}/areas", lambda svc, q, p: queries.area_overview(svc, p, _flag(q, "include_retired"))),
    (rf"/api/areas/{KEY}", queries.following_alias("area", queries.area_detail)),
    (rf"/api/p/{KEY}/area-suggestions", lambda svc, q, p: {"suggestions": queries.area_suggestions(
        svc, p, _one(q, "status") or "open")}),
    (rf"/api/p/{KEY}/knowledge", lambda svc, q, p: queries.knowledge_list(
        svc, p, q=_one(q, "q") or "", type=_one(q, "type") or None, status=_one(q, "status") or None,
        area=_one(q, "area") or None, include_sub_areas=_flag(q, "include_sub_areas"))),
    (rf"/api/p/{KEY}/knowledge/from-sessions", lambda svc, q, p: queries.knowledge_from_sessions(svc, p)),
    (rf"/api/knowledge/{ID}", lambda svc, q, i: queries.knowledge_detail(svc, i)),
    (rf"/api/p/{KEY}/bugs", lambda svc, q, p: {"bugs": [b.to_dict() for b in svc.list_bugs(
        p, _one(q, "status") or None, _one(q, "test") or None, _one(q, "run") or None)]}),
    (rf"/api/bugs/{KEY}", queries.following_alias("bug", queries.bug_detail)),
    (rf"/api/p/{KEY}/anomalies", lambda svc, q, p: queries.anomalies(
        svc, p, _one(q, "status") or "open", _one(q, "area") or None, _one(q, "exploration") or None)),
    (rf"/api/anomalies/{KEY}", queries.following_alias("anomaly", queries.anomaly_detail)),
    (rf"/api/p/{KEY}/sessions", lambda svc, q, p: _sessions(svc, p, q)),
    (rf"/api/sessions/{KEY}", lambda svc, q, k: queries.session_page(svc, k)),
    (rf"/api/artifacts/{KEY}", lambda svc, q, k: queries.artifact_page(svc, k, _opt_int(q, "v"))),
    (rf"/api/sources/{ID}", lambda svc, q, i: queries.source_page(svc, i)),
    (rf"/api/export/{KEY}/{KEY}", lambda svc, q, k, r: _export(svc, k, r, _opt_int(q, "v"))),
    (rf"/api/refs/preview/{KEY}/{ID}", lambda svc, q, k, i: {"preview": queries.ref_preview(
        svc, k, i, _opt_int(q, "v"), _opt_int(q, "step"))}),
    (rf"/api/refs/{KEY}/{ID}", lambda svc, q, k, i: queries.refs_of(svc, k, i)),
]


# ---- writes ----

def _approve(svc, b, t):
    tv = svc.approve_test(t, _int(b, "version"), _bool(b, "accept_observed"), note=UI_APPROVAL_NOTE)
    return {"test": tv.to_dict()}


def _approve_from_runs(svc, b, p):
    """Approve many tests at once from the results of an execution or trial round. Each test is approved at the
    version that ran, only when that version passed, is a draft and is still the test's latest; anything else is
    skipped with its reason. It is the user's action: each approval carries "via: ui, from <source>"."""
    source = _text(b, "source")
    tests = b.get("tests")
    if not isinstance(tests, list) or not tests or not all(isinstance(k, str) for k in tests):
        raise Invalid("tests must be a non-empty list of test keys")
    ran = queries.run_outcomes(svc, p, source)
    approved, skipped = [], []
    for key in dict.fromkeys(tests):
        got = ran.get(key)
        if got is None:
            skipped.append({"test": key, "reason": f"not part of {source}"})
        elif got["outcome"] == "voided":
            skipped.append({"test": key, "reason": "voided run"})
        elif got["outcome"] != "passed":
            skipped.append({"test": key, "reason": "run did not pass"})
        else:
            latest = svc.get_test(key).version
            if svc.get_test(key, got["version"]).status == "approved":
                skipped.append({"test": key, "reason": "already approved"})
            elif latest != got["version"]:
                skipped.append({"test": key, "reason": f"a newer version exists (v{latest})"})
            else:
                try:
                    svc.approve_test(key, got["version"], False, note=f"{UI_APPROVAL_NOTE}, from {source}")
                except QAError as e:  # e.g. observed steps need the user's explicit accept; never accepted here
                    skipped.append({"test": key, "reason": str(e)})
                else:
                    approved.append({"test": key, "version": got["version"]})
    return {"approved": approved, "skipped": skipped}


def _mark(svc, b, t):
    mark = b.get("mark")
    if mark not in MARKS:
        raise Invalid(f"mark must be one of {list(MARKS)}")
    if mark == "obsolete":
        marks = svc.mark_obsolete(t)
    elif mark == "restore":
        marks = svc.restore_test(t)
    elif mark == "needs_change":
        marks = svc.mark_needs_change(t, _text(b, "note"))
    else:
        marks = svc.clear_needs_change(t)
    return {"marks": marks}


def _bulk(svc, b, p):
    action = _text(b, "action")
    target = b.get("target") if action == "move_area" else _text(b, "target", required=False)
    return queries.bulk(svc, p, action, b.get("selection"), target, _text(b, "note", required=False))


def _links(b) -> list[tuple[str, str]]:
    links = b.get("links") or []
    if not isinstance(links, list):
        raise Invalid("links must be a list of {key, kind}")
    out = []
    for link in links:
        if not isinstance(link, dict):
            raise Invalid("each link is {key, kind}")
        out.append((_text(link, "key"), _text(link, "kind", required=False) or "story"))
    return out


def _suggested(svc, b, p):
    keys = b.get("area_keys")
    if not isinstance(keys, list) or not all(isinstance(k, str) for k in keys):
        raise Invalid("area_keys must be a list of area keys")
    return {"sets": [s.to_dict() for s in svc.create_suggested_sets(p, keys)]}


def _knowledge(status):
    return lambda svc, b, i: {"knowledge": svc.revise_knowledge(i, _int(b, "base_version"), status=status,
                                                                note=UI_APPROVAL_NOTE).to_dict()}


def _edit_knowledge(svc, b, i):
    """The user's own wording of a knowledge item. Saving is their decision: the new revision is confirmed, or with
    `draft` stays proposed. Citations and the structured part are kept."""
    status = "proposed" if _bool(b, "draft") else "confirmed"
    return {"knowledge": svc.revise_knowledge(i, _int(b, "base_version"), title=_text(b, "title"),
                                              body=_text(b, "body"), status=status, note=UI_APPROVAL_NOTE).to_dict()}


def _accept_proposal(svc, b, i, version):
    """Accept a pending proposal (or, with `planned`, approve it for its story). The user's note is kept; without one
    the decision records "via: ui", the same as every other UI decision."""
    note = _text(b, "note", required=False)
    return {"knowledge": svc.accept_proposal(i, int(version), note=note or UI_APPROVAL_NOTE,
                                             planned=_bool(b, "planned")).to_dict()}


def _reject_proposal(svc, b, i, version):
    reason = _text(b, "reason")
    return {"knowledge": svc.reject_proposal(i, int(version), reason).to_dict()}


def _activate_proposal(svc, b, i, version):
    note = _text(b, "note", required=False)
    return {"knowledge": svc.activate_planned(i, int(version), note=note or UI_APPROVAL_NOTE).to_dict()}


def _confirm_many(svc, b, p):
    """Confirm the listed waiting proposals together, all or nothing. A stale or planned entry refuses the batch."""
    items = b.get("items")
    if not isinstance(items, list) or not items:
        raise Invalid("items must be a non-empty list of {item_id, version}")
    pairs = []
    for it in items:
        if not isinstance(it, dict) or not isinstance(it.get("item_id"), str) or isinstance(it.get("version"), bool) \
                or not isinstance(it.get("version"), int):
            raise Invalid("each item is {item_id, version}")
        pairs.append((it["item_id"], it["version"]))
    return {"confirmed": [r.to_dict() for r in svc.confirm_many(p, pairs)]}


STEP_KEYS = ("action", "expected", "basis", "citation", "app")


def _edit_steps(b) -> list[dict]:
    steps = b.get("steps")
    if not isinstance(steps, list) or not steps:
        raise Invalid("steps must be a non-empty list of {action, expected, basis, citation}")
    out = []
    for i, s in enumerate(steps, 1):
        if not isinstance(s, dict) or set(s) - set(STEP_KEYS):
            raise Invalid(f"step {i} must be an object with only {', '.join(STEP_KEYS)}")
        for k in ("action", "expected"):
            if not isinstance(s.get(k), str) or not s[k].strip():
                raise Invalid(f"step {i} needs an {k}")
        if s.get("basis", "rule") not in ("rule", "observed", "imported"):
            raise Invalid(f"step {i}: basis must be rule, observed or imported")
        if s.get("citation") is not None and not isinstance(s["citation"], str):
            raise Invalid(f"step {i}: citation must be text")
        if s.get("app") is not None and not isinstance(s["app"], str):
            raise Invalid(f"step {i}: app must be text")
        step = {"action": s["action"].strip(), "expected": s["expected"].strip(),
                "basis": s.get("basis", "rule"), "citation": s.get("citation") or None}
        if s.get("app"):
            step["app"] = s["app"]
        out.append(step)
    return out


def _edit_test(svc, b, t):
    """The user's own edit of a test: always a new version (approved versions never change). Saving is their decision:
    the new version is approved at once (with `accept_observed` when a step only describes current behaviour), or with
    `draft` it stays a draft."""
    preconditions = b.get("preconditions", "")
    if not isinstance(preconditions, str):
        raise Invalid("preconditions must be text")
    steps, draft, accept = _edit_steps(b), _bool(b, "draft"), _bool(b, "accept_observed")
    observed = [i for i, s in enumerate(steps, 1) if s["basis"] == "observed"]
    if observed and not draft and not accept:  # refused before any version is written
        raise NotApproved(f"step(s) {', '.join(map(str, observed))} only describe current behaviour (observed), which "
                          "may include bugs; save with accept_observed, or save as a draft")
    tv = svc.revise_test(t, _int(b, "base_version"), title=_text(b, "title"), preconditions=preconditions.strip(),
                         steps=steps)
    if not draft:
        tv = svc.approve_test(t, tv.version, accept, note=UI_APPROVAL_NOTE)
    return {"test": tv.to_dict()}


def _link_bug(svc, b, k):
    from assay import connectors

    bug = svc.get_bug(k)
    tracker_key = _text(b, "tracker_key").strip()
    url = connectors.issue_url(svc.get_project(bug.project_key), tracker_key)
    return {"bug": svc.mark_bug_filed(k, tracker_key, url, note=UI_APPROVAL_NOTE).to_dict()}


def _run_bugs_add(svc, b, run_id):
    """Link bugs to a run by pasted link or key (any verdict; the verdict never changes). The tracker summary is read
    for an issue Assay does not know yet; if it cannot be read, the key stands in."""
    from assay import connectors

    add, step, note = b.get("add"), b.get("step"), b.get("note")
    if not isinstance(add, list) or not add or not all(isinstance(x, str) for x in add):
        raise Invalid("add must be a list of bug links or keys")
    if step is not None and (isinstance(step, bool) or not isinstance(step, int)):
        raise Invalid("step must be a whole number or null")
    if note is not None and not isinstance(note, str):
        raise Invalid("note must be text or null")
    run = svc.get_run(run_id)
    project = svc.get_project(svc.get_test(run.test_key).project_key)
    results = svc.link_run_bugs(run_id, add, step, note or None, connectors.summary_lookup(project))
    return {"results": results, "linked_bugs": svc.run_bugs(run_id)}


def _run_bugs_remove(svc, b, run_id):
    removed = svc.unlink_run_bug(run_id, _text(b, "bug").strip())
    return {"removed": removed, "linked_bugs": svc.run_bugs(run_id)}


def _knowledge_area(svc, b, i):
    """Put a knowledge item in an area (an area key) or in none (null or ""). A new revision records the change; what
    the item says is unchanged, so it keeps its status."""
    area = b.get("area")
    if area is not None and not isinstance(area, str):
        raise Invalid("area must be an area key or null")
    return {"knowledge": svc.revise_knowledge(i, _int(b, "base_version"), area=area or "",
                                              note=UI_APPROVAL_NOTE).to_dict()}


def _area(fn):
    """An area write answered with the area's new revision."""
    return lambda svc, b, a: {"area": fn(svc, b, a).to_dict()}


def _parent(b) -> str:
    """`parent` for a move: an area key, or null / "" for the top level."""
    v = b.get("parent")
    if v is not None and not isinstance(v, str):
        raise Invalid("parent must be an area key or null")
    return v or ""


def _exclusions(b) -> list[str]:
    v = b.get("exclusions")
    if not isinstance(v, list) or not all(isinstance(x, str) and x.strip() for x in v):
        raise Invalid("exclusions must be a list of non-empty texts")
    return [x.strip() for x in v]


AREA_POSTS: list[tuple[str, Callable[..., Any]]] = [
    # an area the person creates is their own decision: confirmed at once, via: ui
    (rf"/api/p/{KEY}/areas", lambda svc, b, p: {"area": svc.create_area(
        p, _text(b, "name"), _text(b, "description", required=False) or "",
        _text(b, "parent", required=False) or None, note=UI_APPROVAL_NOTE).to_dict()}),
    (rf"/api/areas/{KEY}/rename", _area(lambda svc, b, a: svc.revise_area(
        a, _int(b, "base_version"), name=_text(b, "name"), description=_text(b, "description", required=False)))),
    (rf"/api/areas/{KEY}/move", _area(lambda svc, b, a: svc.revise_area(a, _int(b, "base_version"), parent=_parent(b)))),
    (rf"/api/areas/{KEY}/merge", _area(lambda svc, b, a: svc.merge_area(a, _text(b, "into"), _int(b, "base_version")))),
    (rf"/api/areas/{KEY}/retire", _area(lambda svc, b, a: svc.retire_area(a, _int(b, "base_version")))),
    # user decisions: recorded via: ui on the area revision
    (rf"/api/areas/{KEY}/confirm", _area(lambda svc, b, a: svc.confirm_area(
        a, _int(b, "base_version"), note=UI_APPROVAL_NOTE))),
    (rf"/api/areas/{KEY}/policy", _area(lambda svc, b, a: svc.set_area_action_policy(
        a, _int(b, "base_version"), _text(b, "policy"), note=UI_APPROVAL_NOTE))),
    (rf"/api/areas/{KEY}/exclusions", _area(lambda svc, b, a: svc.revise_area(
        a, _int(b, "base_version"), exclusions=_exclusions(b), note=UI_APPROVAL_NOTE))),
    (rf"/api/tests/{KEY}/areas", lambda svc, b, t: {"areas": queries.edit_test_areas(
        svc, t, b.get("add"), b.get("remove"))}),
    (rf"/api/area-suggestions/{ID}/accept", lambda svc, b, i: {"suggestion": svc.accept_area_suggestion(
        i, note=UI_APPROVAL_NOTE).to_dict()}),
    (rf"/api/area-suggestions/{ID}/dismiss", lambda svc, b, i: {"suggestion": svc.dismiss_area_suggestion(
        i, note=UI_APPROVAL_NOTE).to_dict()}),
]


POST_ROUTES: list[tuple[str, Callable[..., Any]]] = [
    (rf"/api/p/{KEY}/bulk", _bulk),
    (rf"/api/tests/{KEY}/approve", _approve),
    (rf"/api/p/{KEY}/approve-from-runs", _approve_from_runs),
    (rf"/api/tests/{KEY}/mark", _mark),
    (rf"/api/p/{KEY}/sets", lambda svc, b, p: {"set": svc.create_set(
        p, _text(b, "name"), _text(b, "description", required=False) or "").to_dict()}),
    (rf"/api/sets/{KEY}/rename", lambda svc, b, s: {"set": svc.rename_set(
        s, _text(b, "name"), _text(b, "description", required=False)).to_dict()}),
    (rf"/api/sets/{KEY}/archive", lambda svc, b, s: {"set": svc.archive_set(s).to_dict()}),
    (rf"/api/p/{KEY}/sets/suggested", _suggested),
    (rf"/api/p/{KEY}/plans", lambda svc, b, p: {"plan": svc.create_plan(
        p, _text(b, "name"), _text(b, "description", required=False) or "", _links(b)).to_dict()}),
    (rf"/api/plans/{KEY}/rename", lambda svc, b, p: {"plan": svc.rename_plan(
        p, _text(b, "name"), _text(b, "description", required=False)).to_dict()}),
    (rf"/api/plans/{KEY}/link", lambda svc, b, p: {"plan": svc.link_plan(
        p, _text(b, "key"), _text(b, "kind", required=False) or "story").to_dict()}),
    (rf"/api/plans/{KEY}/unlink", lambda svc, b, p: {"plan": svc.unlink_plan(p, _text(b, "key")).to_dict()}),
    (rf"/api/marks/{ID}/dismiss", lambda svc, b, i: {"mark": svc.dismiss_pair_mark(i, _text(b, "note"))}),
    (rf"/api/marks/{ID}/close", lambda svc, b, i: {"mark": svc.close_pair_mark(i, _text(b, "note"))}),
    (rf"/api/knowledge/{ID}/retire", lambda svc, b, i: svc.retire_knowledge(
        i, _text(b, "into", required=False) or None, _text(b, "note"))),
    (rf"/api/knowledge/{ID}/confirm", _knowledge("confirmed")),
    (rf"/api/knowledge/{ID}/dispute", _knowledge("disputed")),
    (rf"/api/knowledge/{ID}/area", _knowledge_area),
    (rf"/api/knowledge/{ID}/edit", _edit_knowledge),
    (rf"/api/knowledge/{ID}/proposals/(\d+)/accept", _accept_proposal),
    (rf"/api/knowledge/{ID}/proposals/(\d+)/reject", _reject_proposal),
    (rf"/api/knowledge/{ID}/proposals/(\d+)/activate", _activate_proposal),
    (rf"/api/p/{KEY}/knowledge/confirm-many", _confirm_many),
    (rf"/api/tests/{KEY}/edit", _edit_test),
    # A bug draft: the user words it, dismisses it, or links the tracker issue it became. Filing it in the tracker
    # stays in Claude Code ("file bug ACME-B3"), where the tracker write is approved.
    (rf"/api/bugs/{KEY}/edit", lambda svc, b, k: {"bug": svc.update_bug(
        k, summary=_text(b, "summary"), description=_text(b, "description", required=False)).to_dict()}),
    (rf"/api/bugs/{KEY}/dismiss", lambda svc, b, k: {"bug": svc.dismiss_bug(
        k, _text(b, "note", required=False) or UI_APPROVAL_NOTE).to_dict()}),
    (rf"/api/bugs/{KEY}/link", _link_bug),
    (rf"/api/runs/{ID}/bugs", _run_bugs_add),
    (rf"/api/runs/{ID}/bugs/remove", _run_bugs_remove),
    (rf"/api/questions/{ID}/answer", lambda svc, b, i: {"question": svc.answer_question(
        i, _text(b, "resolution"), record_source=_bool(b, "record", True), note=UI_APPROVAL_NOTE).to_dict()}),
    (rf"/api/sessions/{KEY}/close", lambda svc, b, k: {"session": svc.close_session(k).to_dict()}),
    (rf"/api/sessions/{KEY}/cancel", lambda svc, b, k: {"session": svc.close_session(k, cancel=True).to_dict()}),
    (rf"/api/sessions/{KEY}/gates/([a-z][a-z0-9_]*)/approve", lambda svc, b, k, g: {
        "gate": svc.approve_gate(k, g, _text(b, "note", required=False) or UI_APPROVAL_NOTE).to_dict()}),
    (rf"/api/artifacts/{KEY}/approve", lambda svc, b, k: {"artifact": svc.approve_artifact(
        k, _int(b, "version"), UI_APPROVAL_NOTE).to_dict()}),
    *AREA_POSTS,
]

_COMPILED = {method: [(re.compile(pattern + r"\Z"), fn) for pattern, fn in routes]
             for method, routes in (("GET", GET_ROUTES), ("POST", POST_ROUTES))}


def handle(svc_factory: Callable[[], Any], method: str, path: str, query_string: str, body: dict | None):
    """Run one API call. Returns a dict (sent as {"ok": true, ...}) or a File; raises QAError on failure."""
    for rx, fn in _COMPILED.get(method, []):
        m = rx.match(path)
        if m:
            svc = svc_factory()
            getattr(svc, "alias_hits", []).clear()  # only the CLI reads alias_hits; the long-lived UI service must not grow it
            if method == "GET":
                return fn(svc, parse_qs(query_string, keep_blank_values=True), *m.groups())
            return fn(svc, body or {}, *m.groups())
    raise NotFound(f"no {method} route {path}")
