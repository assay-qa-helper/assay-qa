"""Markdown export of artifacts, runs, executions, a session's questions and whole sessions.

Every document stands alone: YAML front matter, the body, and a References table that resolves each inline reference
(`[KEY vN]`) by kind, key, version, title and a short excerpt. Links are added only when `ui.base_url` is set. Page HTML
is never exported. The final text of every file goes through a secrets pass before it is returned or written."""
from __future__ import annotations

import json
import re
import shutil
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote
from uuid import UUID

from assay import __version__, apps, config, network, paths, secrets
from assay.errors import Invalid, NotFound
from assay.ui import queries

KINDS = ("artifact", "run", "execution", "questions", "session", "source", "test", "tests")
EXCERPT_MAX = 200
_KEYED = ("test", "artifact", "session", "bug", "execution", "area")  # kinds whose page is addressed by key


@dataclass
class ExportResult:
    path: Path
    files: list[Path]
    masked: list[str]


def ref_href(project: str, kind: str, ident, step: int | None = None) -> str | None:
    """Where a reference leads in the UI (the hash routes of `refHref` in ui/static/refs.mjs), or None."""
    if not ident:
        return None
    p, k = f"#/p/{quote(project, safe='')}", quote(str(ident), safe="")
    if kind == "run":
        return f"#/runs/{k}/step/{step}" if step else f"#/runs/{k}"
    routes = {"knowledge": "knowledge", "test": "tests", "artifact": "artifacts", "session": "sessions",
              "bug": "bugs", "execution": "executions", "area": "areas"}
    return f"{p}/{routes[kind]}/{k}" if kind in routes else None


def _is_uuid(text) -> bool:
    try:
        UUID(str(text))
        return True
    except ValueError:
        return False


_VALUES: ContextVar[list[str]] = ContextVar("export_secret_values", default=[])
_EARLY, _KEEP = "", ""  # a hit masked before the text was clipped or escaped; an existing marker


def _early(text) -> str:
    """Mask known secrets in a text before it is clipped, escaped or collapsed (which would hide the value from the
    final pass). Each hit becomes a private marker, so the final pass still counts it in `masked`."""
    text = "" if text is None else str(text)
    values = _VALUES.get()
    if not values:
        return text
    text = secrets.scrub(text.replace(secrets.REDACTED, _KEEP), values)
    return text.replace(secrets.REDACTED, _EARLY).replace(_KEEP, secrets.REDACTED)


def _cell(text) -> str:
    return re.sub(r"\s+", " ", _early(text)).strip().replace("|", "\\|")


def _clip(text: str | None, size: int = EXCERPT_MAX) -> str:
    text = re.sub(r"\s+", " ", text or "").strip()
    return text if len(text) <= size else text[:size - 1].rstrip() + "…"


def _yaml(value) -> str:
    if value is None:
        return "null"
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    return json.dumps(_early(value), ensure_ascii=False)


def _front(project, key, version, session, author, now: datetime, extra=()) -> str:
    stamp = (now if now.tzinfo else now.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)
    rows = [("project", project), ("key", key), ("version", version), ("session", session), ("author", author),
            ("exported_at", stamp.strftime("%Y-%m-%dT%H:%M:%SZ")), ("assay_version", __version__), *extra]
    return "---\n" + "".join(f"{k}: {_yaml(v)}\n" for k, v in rows) + "---\n"


def _base_url() -> str | None:
    return ((config.load().get("ui") or {}).get("base_url")) or None


class _Refs:
    """The references one document makes: inline text for each, and the References table at the end."""

    def __init__(self, svc, project: str):
        self.svc, self.project, self.base = svc, project, _base_url()
        self.rows: dict[tuple, dict] = {}

    def ref(self, kind, ident, *, key=None, version=None, step=None, title=None) -> str:
        ident = str(ident) if ident is not None else None
        if key is None and ident and not _is_uuid(ident):
            key = ident
        elif key is None and ident and kind in _KEYED:  # an id of a keyed record: name it by its key
            with self.svc.db.connect() as conn:
                key = (queries._labels(conn, kind, [UUID(ident)]).get(UUID(ident)) or {}).get("key")
            ident = key or ident
        if key and kind in _KEYED:
            ident = key
        label = key or f"{kind}-{str(ident)[:8]}"
        self.rows.setdefault((kind, ident or key, version, step),
                             {"kind": kind, "ident": ident or key, "label": label, "version": version, "step": step,
                              "title": title})
        text = f"[{label} v{version}]" if version else f"[{label}]"
        url = ref_href(self.project, kind, key if kind in _KEYED else ident, step) if self.base else None
        return f"[{text[1:-1]}]({self.base}/{url})" if url else text

    def from_object(self, kind, ident, version=None) -> None:
        """Add the refs the object itself makes (refs_all, outgoing; for a versioned object, those of that version)."""
        rid = self._uuid(kind, str(ident))
        for row in queries.refs_of(self.svc, kind, rid)["from"]:
            if version is None or row["from_version"] in (None, version):
                o = _other_end(row, kind, rid)
                self.ref(o["kind"], o["id"], key=o["key"], version=o["version"], step=o["step"], title=o["title"])

    def _uuid(self, kind, ident):
        if _is_uuid(ident):
            return ident
        with self.svc.db.connect() as conn:
            return str(self.svc._resolve_ref_key(conn, self.svc._project_row(conn, self.project)["id"], kind, ident))

    def _describe(self, row) -> tuple[str, str]:
        title = row["title"] or ""
        try:
            pv = queries.ref_preview(self.svc, row["kind"], self._uuid(row["kind"], row["ident"]), row["version"],
                                     row["step"])
        except (NotFound, Invalid, KeyError):
            return title, ""
        kind = row["kind"]
        if kind == "knowledge":
            return pv["title"], pv["body"]
        if kind == "test":
            steps = pv.get("steps") or []
            return pv["title"], "; ".join(f"{i}. {s['action']} → {s['expected']}" for i, s in enumerate(steps, 1))
        if kind == "run":
            parts = [f"step {row['step']} {pv['status']}"] if row["step"] else [pv["status"] or ""]
            parts += [pv.get("actual") or ""]
            return title or f"{pv['test_key']} run", ": ".join(p for p in parts if p)
        if kind == "artifact":
            return pv["title"], pv["excerpt"]
        return pv.get("title") or title, pv.get("status") or ""

    def table(self) -> str:
        out = ["## References", ""]
        if not self.rows:
            return "\n".join(out + ["None."]) + "\n"
        out += ["| Kind | Key | Version | Title | Excerpt |", "| --- | --- | --- | --- | --- |"]
        for row in self.rows.values():
            title, excerpt = self._describe(row)
            if row["step"]:
                title = f"{title} (step {row['step']})"
            out.append(f"| {row['kind']} | {_cell(row['label'])} | {row['version'] or ''} | {_cell(title)} | "
                       f"{_cell(_clip(_early(excerpt)))} |")  # masked before the cut: a split secret would survive it
        return "\n".join(out) + "\n"


def _other_end(row: dict, kind: str, rid) -> dict:
    """A refs_of row seen from record (kind, rid): the other end."""
    out = row["from_kind"] == kind and str(row["from_id"]) == str(rid)
    side = "to" if out else "from"
    return {"kind": row[f"{side}_kind"], "id": row[f"{side}_id"], "key": row.get(f"{side}_key"),
            "version": row.get(f"{side}_version"), "step": row.get(f"{side}_step") if side == "to" else None,
            "title": row.get("title"), "outgoing": out}


def _text_of(value) -> str:
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, sort_keys=True)


# ---- the five kinds ----

def _artifact_doc(svc, key, version, now) -> tuple[str, str]:
    art, v = svc.get_artifact(key, version)
    refs = _Refs(svc, art.project_key)
    out = [_front(art.project_key, art.key, v.version, art.session_key, v.author, now), f"# {v.title}", "",
           f"_{art.kind.replace('_', ' ')}, version {v.version}, {v.status}_", "", v.body_md.strip(), ""]
    findings = (v.data or {}).get("findings")
    if isinstance(findings, list) and findings:
        out += ["## Findings", ""]
        for i, f in enumerate(findings, 1):
            if not isinstance(f, dict):
                out.append(f"{i}. {_text_of(f)}")
                continue
            ident = f.get("id", i)
            head = next((f[k] for k in ("text", "title", "summary") if f.get(k)), None)
            rest = [f"{k}: {_text_of(x)}" for k, x in f.items() if k not in ("id", "text", "title", "summary", "refs")]
            links = []
            for text in f.get("refs") or []:
                try:
                    target, rel = svc.parse_ref(art.project_key, text)
                    links.append(f"{rel} {refs.ref(target.kind, target.id, version=target.version, step=target.step)}")
                except (Invalid, NotFound):
                    links.append(text)
            line = f"{i}. **{ident}**" + (f" {_text_of(head)}" if head else "")
            out.append(line + (f" ({'; '.join(rest)})" if rest else "") + (f" See {', '.join(links)}." if links else ""))
        out.append("")
    refs.from_object("artifact", art.id, v.version)
    out.append(refs.table())
    return f"{art.key}-v{v.version}.md", "\n".join(out)


def _evidence_note(ev, links: dict | None) -> str:
    asset = (links or {}).get(ev["id"])
    return f"![{ev['label']}]({asset})" if asset else f"{ev['label']} ({ev.get('kind') or ev['media_type']})"


def _is_page_html(ev) -> bool:
    return ev.get("kind") == "page_html" or (ev.get("kind") is None and ev.get("media_type") == "text/html")


def _run_doc(svc, run_id, now, assets: dict | None) -> tuple[str, str]:
    d = queries.run_page(svc, run_id)
    run, project = d["run"], d["project"]
    with svc.db.connect() as conn:
        row = conn.execute("select s.key from runs r join sessions s on s.id = r.session_id where r.id = %s",
                           (run["id"],)).fetchone()
    refs = _Refs(svc, project)
    out = [_front(project, f"run-{run['id'][:8]}", None, row["key"] if row else None, run["author"], now),
           f"# Run of {run['test_key']}: {d['test_title']}", ""]
    test = refs.ref("test", run["test_key"], key=run["test_key"], version=run["test_version"], title=d["test_title"])
    out += [f"- Test: {test}", f"- Verdict: {'Data issue' if run['verdict'] == 'data_issue' else run['verdict'] or run['status']}",
            f"- Environment: {run['environment']}", f"- Method: {run['method']}" + (f", {run['driver']}" if run["driver"] else ""),
            f"- Started: {run['created_at']}", f"- Finished: {run['finished_at'] or 'not finished'}"]
    where = apps.where_lines(run.get("apps"))
    if where:
        out.insert(-2, "- Where: " + "; ".join(where))
    if run.get("execution_key"):
        out.append(f"- Execution: {refs.ref('execution', run['execution_key'], key=run['execution_key'])}")
    if run.get("voided_at"):
        out.append(f"- Void: {run['void_reason']}"
                   + (f" (replaced by {refs.ref('run', run['replaced_by'])})" if run.get("replaced_by") else ""))
    if run.get("video") == "unavailable":
        out.append(f"- Video unavailable: {run['video_reason']}")
    out += ["", "## Result", "", run["actual"] or "No result text.", ""]
    if run.get("failure_summary"):
        out += [f"Failure summary: {run['failure_summary']}", ""]
    if run.get("observations"):
        out += ["## Observations", ""] + [f"- {o}" for o in run["observations"]] + [""]
    recorded = {s["step"]: s for s in run.get("steps") or []}
    evidence = {k: [e for e in v if not _is_page_html(e)] for k, v in d["evidence_by_step"].items()}
    out += ["## Steps", ""]
    for s in d["version_steps"]:
        n, rec = s["step"], recorded.get(s["step"])
        action = f"[{s['app']}] {s['action']}" if s.get("app") else s["action"]
        out += [f"### Step {n}: {action}", "", f"- Status: {rec['status'] if rec else 'not run'}",
                f"- Expected: {(rec or {}).get('expected') or s['expected']}"]
        if rec:
            out.append(f"- Actual: {rec['actual'] or ''}")
            if rec.get("reason"):
                out.append(f"- Reason: {rec['reason']}")
            if rec.get("data_note"):
                out.append(f"- Data used: {rec['data_note']}")
            rule = rec.get("rule") or {}
            for item in rule.get("items") or []:
                out.append(f"- Rule: {refs.ref('knowledge', item['item_id'], version=item['version'])}")
        for ev in evidence.get(str(n), []):
            out.append(f"- Evidence: {_evidence_note(ev, assets)}")
        out.append("")
    loose = evidence.get("none", [])
    if loose:
        out += ["## Evidence", ""] + [f"- {_evidence_note(ev, assets)}" for ev in loose] + [""]
    if d["linked_bugs"]:
        out += ["## Bugs", ""]
        for b in d["linked_bugs"]:
            out.append(f"- {refs.ref('bug', b['key'], key=b['key'], title=b['summary'])}"
                       + (f" ({b['tracker_key']})" if b.get("tracker_key") else "")
                       + f", {b['status']}" + (f", step {b['step']}" if b.get("step") else ""))
        out.append("")
    refs.from_object("run", run["id"])
    out.append(refs.table())
    return f"run-{run['id'][:8]}.md", "\n".join(out)


def _execution_doc(svc, key, now) -> tuple[str, str]:
    e = svc.get_execution(key)
    refs = _Refs(svc, e.project_key)
    run_ids = [r for i in e.items for r in i.run_ids]
    with svc.db.connect() as conn:
        sessions = {r["key"] for r in conn.execute(
            "select distinct s.key from runs r join sessions s on s.id = r.session_id where r.id = any(%s::uuid[])",
            (run_ids,))}
    out = [_front(e.project_key, e.key, None, next(iter(sessions)) if len(sessions) == 1 else None, e.created_by, now),
           f"# Execution {e.key}: {e.title}", "",
           f"- Status: {e.status}", f"- Environment: {e.environment}", f"- Started: {e.created_at}",
           f"- Finished: {e.finished_at or 'not finished'}"]
    if e.parent_key:
        out.append(f"- Rerun of: {refs.ref('execution', e.parent_key, key=e.parent_key)}")
    if e.plan_keys:
        out.append("- Plans: " + ", ".join(e.plan_keys))
    if e.sub_keys:
        out.append("- Reruns: " + ", ".join(refs.ref("execution", k, key=k) for k in e.sub_keys))
    out += ["", "## Tests", "", "| Test | Verdict | First | Final | Runs |", "| --- | --- | --- | --- | --- |"]
    for i in e.items:
        runs = ", ".join(refs.ref("run", r) for r in i.run_ids) or "none"
        out.append(f"| {refs.ref('test', i.test_key, key=i.test_key, version=i.version)} | {i.verdict} | "
                   f"{i.first_verdict or ''} | {i.final_verdict or ''} | {runs} |")
    refs.from_object("execution", e.key)
    out += ["", refs.table()]
    return f"{e.key}.md", "\n".join(out)


def _questions_body(page, refs: _Refs, heading: str) -> list[str]:
    out = [heading, ""]
    if not page["questions"]:
        return out + ["No questions.", ""]
    for n, q in enumerate(page["questions"], 1):
        out += [f"### Q{n}: {q['status']}", "", q["text"].strip(), ""]
        if q["resolution"]:
            out += [f"**Answer:** {q['resolution'].strip()}", ""]
        links = []
        for row in q["refs"]:
            o = _other_end(row, "question", q["id"])
            links.append(refs.ref(o["kind"], o["id"], key=o["key"], version=o["version"], step=o["step"],
                                  title=o["title"]))
        if links:
            out += ["About: " + ", ".join(links), ""]
    return out


def _questions_doc(svc, key, now) -> tuple[str, str]:
    page = queries.session_page(svc, key)
    s = page["session"]
    refs = _Refs(svc, s["project_key"])
    out = [_front(s["project_key"], s["key"], None, s["key"], s["created_by"], now),
           f"# Questions and answers: {s['title'] or s['subject_ref']}", ""]
    out += _questions_body(page, refs, "## Questions")
    out.append(refs.table())
    return f"{s['key']}-questions.md", "\n".join(out)


def _source_doc(svc, ref, now) -> tuple[str, str]:
    """A source verbatim (the tech analyst's code report), one file named after its origin and when it was saved."""
    src = svc.get_source(ref)
    stamp = src.created_at.astimezone(timezone.utc).strftime("%Y%m%d-%H%M")
    name = re.sub(r"[^A-Za-z0-9_-]+", "-", src.origin).strip("-") + f"-{stamp}.md"
    return name, "\n".join([_front(src.project_key, src.origin, None, None, src.author, now),
                            src.content.strip(), ""])


def _session_docs(svc, key, now) -> dict[str, str]:
    page = queries.session_page(svc, key)
    s = page["session"]
    refs = _Refs(svc, s["project_key"])
    files: dict[str, str] = {}
    out = [_front(s["project_key"], s["key"], None, s["key"], s["created_by"], now),
           f"# Session {s['key']}: {s['title'] or s['subject_ref']}", "",
           f"- Subject: {s['subject_kind']} {s['subject_ref']}", f"- Status: {s['display_status']}",
           f"- Started by: {s['created_by']}", ""]
    out += ["## Gates", ""]
    out += [f"- {g}: approved by {a['approver']}" for g, a in page["gates"].items()] or ["None approved."]
    out += ["", "## Artifacts", ""]
    if page["artifacts"]:
        out += ["| Artifact | Kind | Version | Status | Title | File |", "| --- | --- | --- | --- | --- | --- |"]
    else:
        out.append("None.")
    for a in sorted(page["artifacts"], key=lambda a: a["key"]):
        name, text = _artifact_doc(svc, a["key"], a["latest_version"], now)
        files[f"{s['key']}/{name}"] = text
        out.append(f"| {refs.ref('artifact', a['key'], key=a['key'], version=a['latest_version'], title=a['title'])} | "
                   f"{a['kind']} | {a['latest_version']} | {a['status']} | {_cell(a['title'])} | {name} |")
    out.append("")
    if page.get("code_reports"):
        out += ["## Code analysis", ""]
        for r in page["code_reports"]:
            name, text = _source_doc(svc, r["id"], now)
            files[f"{s['key']}/{name}"] = text
            out.append(f"- {_cell(r['title'])} ({r['author']}): {name}")
        out.append("")
    out += _questions_body(page, refs, "## Questions")
    if page["proposals"]:
        out += ["## Proposed knowledge", ""]
        out += [f"- {refs.ref('knowledge', p['item_id'], version=p['version'], title=p['title'])}"
                for p in page["proposals"]] + [""]
    refs.from_object("session", s["id"])
    out.append(refs.table())
    files[f"{s['key']}/index.md"] = "\n".join(out)
    return files


# ---- tests ----

def _pinned(svc, t):
    """The version an export names: the latest approved one, else the latest."""
    if t.status == "approved":
        return t
    history = svc.test_history(t.key)
    return next((x for x in reversed(history) if x.status == "approved"), history[-1])


def _origin_text(refs: _Refs, t) -> str:
    """Where a test came from, worded as the test page words it."""
    if not t.origin_session or t.provenance == "unknown":
        return "origin not recorded"
    session = refs.ref("session", t.origin_session, key=t.origin_session)
    if t.provenance == "inferred":
        return f"probably from {session} (by time)"
    return f"From {session} ({t.provenance})"


def step_action(s) -> str:
    """The action as shown to people: prefixed with its app when the step names one."""
    return f"[{s.app}] {s.action}" if getattr(s, "app", None) else s.action


def _step_basis(s) -> str:
    quote = s.citation.split("::", 1)[1] if s.citation and "::" in s.citation else None
    return s.basis + (f", cites “{quote}”" if quote else "")


def _test_text(svc, v, now) -> tuple[str, str]:
    refs = _Refs(svc, v.project_key)
    out = [_front(v.project_key, v.key, v.version, v.origin_session, v.author, now,
                  [("origin_session", v.origin_session), ("provenance", v.provenance)]),
           f"# {v.title}", "", f"_{v.key}, version {v.version}, {v.status}_", "", f"- Origin: {_origin_text(refs, v)}"]
    if v.story_ref:
        out.append(f"- Story: {v.story_ref}")
    if v.areas:
        out.append(f"- Areas: {', '.join(refs.ref('area', a, key=a) for a in v.areas)}")
    if v.preconditions:
        out += ["", "## Preconditions", "", v.preconditions.strip()]
    out += ["", "## Steps", "", "| # | Action | Expected | Basis |", "| --- | --- | --- | --- |"]
    out += [f"| {i} | {_cell(step_action(s))} | {_cell(s.expected)} | {_cell(_step_basis(s))} |"
            for i, s in enumerate(v.steps, 1)]
    if v.knowledge_revision_ids:
        with svc.db.connect() as conn:
            revs = conn.execute("select item_id, version, title from knowledge_revisions where id = any(%s::uuid[]) "
                                "order by created_at", (list(v.knowledge_revision_ids),)).fetchall()
        out += ["", "Knowledge: " + ", ".join(refs.ref("knowledge", r["item_id"], version=r["version"], title=r["title"])
                                               for r in revs)]
    refs.from_object("test", v.key, v.version)
    out += ["", refs.table()]
    return f"{v.key}-v{v.version}.md", "\n".join(out)


def _test_doc(svc, key, version, now) -> tuple[str, str]:
    t = svc.get_test(key, version) if version is not None else _pinned(svc, svc.get_test(key))
    return _test_text(svc, t, now)


def _tests_docs(svc, ref, project, area, now) -> dict[str, str]:
    """One file per test and an index, for a session's tests (`ref`), every test of a project or one area's."""
    if sum(x is not None for x in (ref, project, area)) != 1:
        raise Invalid("export tests needs exactly one scope: a session key, --project or --area")
    session = None
    if ref:
        session = svc.get_session(ref)
        project, label, folder = session.project_key, session.key, f"{session.key}/tests"
        tests = [t for t in svc.list_tests(project) if t.origin_session == session.key]
    elif project:
        label, folder = project, f"{project}/tests"
        tests = svc.list_tests(project)
    else:
        a = svc.get_area(area)
        project, label, folder = a.project_key, a.key, f"{a.project_key}/tests/{a.key}"
        tests = svc.list_tests(project, area=a.key)
    refs = _Refs(svc, project)
    files: dict[str, str] = {}
    out = [_front(project, label, None, session.key if session else None, None, now),
           f"# Tests of {label}" + (f": {session.title}" if session and session.title else ""), "",
           f"{len(tests)} test{'' if len(tests) == 1 else 's'}.", ""]
    if tests:
        out += ["| Test | Version | Status | Title | Origin | File |", "| --- | --- | --- | --- | --- | --- |"]
    for t in tests:
        v = _pinned(svc, t)
        file = f"{v.key}.md"
        files[f"{folder}/{file}"] = _test_text(svc, v, now)[1]
        out.append(f"| {refs.ref('test', v.key, key=v.key, version=v.version, title=v.title)} | {v.version} | "
                   f"{v.status} | {_cell(v.title)} | {_cell(_origin_text(refs, v))} | {file} |")
    out += ["", refs.table()]
    files[f"{folder}/index.md"] = "\n".join(out)
    return files


# ---- the secrets pass ----

def _mask(name: str, text: str, values: list[str]) -> tuple[str, list[str]]:
    before = text.count(secrets.REDACTED)
    text = secrets.scrub(text, values)
    hits = [f"{name}: secret value"] * (text.count(secrets.REDACTED) - before + text.count(_EARLY))
    text = text.replace(_EARLY, secrets.REDACTED)
    text, tokens = network.redact_text_counted(text)
    text, urls = network.redact_urls_counted(text)
    tokens += urls
    return text, hits + [f"{name}: token pattern"] * tokens


def _build(svc, kind, ref, version, now, assets=None, project=None, area=None) -> dict[str, str]:
    if kind not in KINDS:
        raise Invalid(f"export kind must be one of {list(KINDS)}")
    if version is not None and kind not in ("artifact", "test"):
        raise Invalid("--version applies to artifacts and tests only")
    if (project or area) and kind != "tests":
        raise Invalid("--project and --area apply to tests only")
    if ref is None and kind != "tests":
        raise Invalid(f"export {kind} needs a key")
    now = now or datetime.now(timezone.utc)
    if kind == "tests":
        return _tests_docs(svc, ref, project, area, now)
    if kind == "test":
        name, text = _test_doc(svc, ref, version, now)
    elif kind == "artifact":
        name, text = _artifact_doc(svc, ref, version, now)
    elif kind == "run":
        name, text = _run_doc(svc, svc._uuid(ref, "run id"), now, assets)
    elif kind == "execution":
        name, text = _execution_doc(svc, ref, now)
    elif kind == "questions":
        name, text = _questions_doc(svc, ref, now)
    elif kind == "source":
        name, text = _source_doc(svc, ref, now)
    else:
        return _session_docs(svc, ref, now)
    return {name: text}


def render_masked(svc, kind, ref, version=None, *, now=None, assets=None, project=None,
                  area=None) -> tuple[dict[str, str], list[str]]:
    values, masked, out = secrets.known_values(), [], {}
    token = _VALUES.set(values)
    try:
        files = _build(svc, kind, ref, version, now, assets, project, area)
    finally:
        _VALUES.reset(token)
    for name, text in files.items():
        out[name], hits = _mask(name, text, values)
        masked += hits
    return out, masked


def render(svc, kind, ref, version=None, *, now=None, project=None, area=None) -> dict[str, str]:
    """Relative file name -> text, after the secrets pass."""
    return render_masked(svc, kind, ref, version, now=now, project=project, area=area)[0]


def export(svc, kind, ref, version=None, out_dir=None, with_evidence=False, project=None, area=None) -> ExportResult:
    """Write the export under `out_dir` (default `~/.assay/exports/`). With `with_evidence` a run's screenshots are
    copied to `assets/` and linked; page HTML is never copied. Tests take one scope: a session `ref`, `project` or
    `area`, and are written to `<project>/tests/` (a session's under its key)."""
    root = Path(out_dir) if out_dir else paths.exports_dir()
    copies: dict[str, tuple[Path, str]] = {}
    links: dict[str, str] = {}
    if with_evidence and kind == "run":
        for ev in queries.run_page(svc, svc._uuid(ref, "run id"))["run"]["evidence"]:
            if ev.get("kind") == "screenshot":
                src = svc.evidence_file(ev["id"])[0]
                name = f"assets/{ev['id'][:8]}-{re.sub(r'[^A-Za-z0-9]+', '-', ev['label']).strip('-')[:40]}{src.suffix}"
                copies[ev["id"]], links[ev["id"]] = (src, name), name
    files, masked = render_masked(svc, kind, ref, version, assets=links, project=project, area=area)
    written = []
    for name, text in files.items():
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
        written.append(target)
    for src, name in copies.values():
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, target)
        written.append(target)
    path = root / ref if kind == "session" else written[0].parent if kind == "tests" else written[0]
    return ExportResult(path, written, masked)
