"""A static HTML report of tests, runs and evidence: one folder (index.html + evidence/) under ~/.assay/reports.

Local only: evidence comes from internal apps, so the report is never published. Everything from the app,
the tracker or observations is HTML-escaped; the page has no scripts."""
from __future__ import annotations

import html
import json
import mimetypes
import re
import shutil
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

from assay import apps, paths
from assay.export_md import step_action
from assay.errors import Invalid, NotFound

SCOPES = ("area", "story", "test", "run")
TEXT_LIMIT = 200_000
VERDICT_CLASS = {"pass": "ok", "runnable": "ok", "fail": "bad", "mismatch": "bad", "blocked": "warn",
                 "not_runnable": "warn", "data_issue": "warn", None: "muted"}

CSS = """
:root{--bg:#fbfbfa;--fg:#1d1d1b;--muted:#6b6b66;--line:#e3e2de;--card:#fff;--ok:#1f7a45;--bad:#b3261e;
--warn:#9a6700;--chip:#efeee9;--code:#f4f3ef}
@media (prefers-color-scheme:dark){:root{--bg:#161615;--fg:#ecebe7;--muted:#a3a29c;--line:#2f2e2b;--card:#1e1e1c;
--ok:#5cc98a;--bad:#f2867d;--warn:#e3b341;--chip:#2a2a27;--code:#232320}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.5 -apple-system,
BlinkMacSystemFont,"Segoe UI",sans-serif}main{max-width:1100px;margin:0 auto;padding:24px 16px 64px}
h1{font-size:24px;margin:0 0 4px}h2{font-size:18px;margin:32px 0 12px}h3{font-size:16px;margin:0}
.muted{color:var(--muted)}.card{background:var(--card);border:1px solid var(--line);border-radius:10px;
padding:16px;margin:12px 0}.row{display:flex;gap:8px;align-items:baseline;flex-wrap:wrap}
.chip{background:var(--chip);border-radius:999px;padding:1px 9px;font-size:12px}
.ok{color:var(--ok)}.bad{color:var(--bad)}.warn{color:var(--warn)}table{border-collapse:collapse;width:100%}
td,th{border-top:1px solid var(--line);padding:6px 8px;text-align:left;vertical-align:top}th{font-size:13px;
color:var(--muted);font-weight:600}pre{background:var(--code);padding:10px;border-radius:6px;overflow:auto;
max-height:360px;white-space:pre-wrap;word-break:break-word;font-size:12.5px}img,video{max-width:100%;
border:1px solid var(--line);border-radius:6px;margin:6px 0}.evidence{display:grid;
grid-template-columns:repeat(auto-fill,minmax(260px,1fr));gap:12px}.run{border-top:1px dashed var(--line);
margin-top:12px;padding-top:12px}blockquote{margin:2px 0;padding-left:10px;border-left:3px solid var(--line);
color:var(--muted)}summary{cursor:pointer}
.bar{display:flex;gap:10px;flex-wrap:wrap;margin:12px 0}.stat{background:var(--card);border:1px solid var(--line);
border-radius:10px;padding:8px 14px;min-width:96px}.stat b{display:block;font-size:22px}
details.test{background:var(--card);border:1px solid var(--line);border-radius:10px;margin:10px 0}
details.test>summary{list-style:none;padding:12px 16px;display:flex;gap:10px;align-items:baseline;flex-wrap:wrap}
details.test>summary::-webkit-details-marker{display:none}details.test>summary:before{content:"▸";color:var(--muted)}
details.test[open]>summary:before{content:"▾"}details.test>.body{padding:0 16px 16px}
.badge{border-radius:6px;padding:1px 8px;font-size:12px;font-weight:600;border:1px solid currentColor}
.carousel{display:flex;gap:12px;overflow-x:auto;scroll-snap-type:x mandatory;padding-bottom:8px}
.carousel figure{flex:0 0 min(640px,88%);scroll-snap-align:start;margin:0}
.carousel figure img{width:100%}.count{float:right;color:var(--muted);font-size:12px}
.net td{font-size:13px}.net .path{word-break:break-all}.req{margin:4px 0}.req>summary{font-family:ui-monospace,
SFMono-Regular,Menlo,monospace;font-size:12.5px}.kv{font-size:12px}.kv td{padding:2px 6px}
"""


def _e(value) -> str:
    return html.escape("" if value is None else str(value))


def _when(value) -> str:
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d %H:%M")
    return _e(value)


class _Builder:
    def __init__(self, svc, folder: Path):
        self.svc = svc
        self.folder = folder
        self.evidence_dir = folder / "evidence"
        self.evidence_dir.mkdir(parents=True, exist_ok=True)
        self.sources = {}

    def quote(self, citation: str | None) -> str:
        if not citation or "::" not in citation:
            return ""
        sid, text = citation.split("::", 1)
        title = self.sources.get(sid)
        if title is None:
            try:
                title = self.svc.get_source(sid.strip()).title
            except Exception:
                title = "source"
            self.sources[sid] = title
        return f'<blockquote>{_e(title)}: “{_e(text)}”</blockquote>'

    def evidence(self, ev) -> str:
        ext = mimetypes.guess_extension(ev.media_type) or ""
        if ev.media_type == "text/plain":
            ext = ".txt"
        name = f"{ev.sha256[:12]}{ext}"
        try:  # through the store: the cache, else the database; never the row's stored path
            src = self.svc.evidence_file(str(ev.id))[0]
        except NotFound:
            src = None
        if src is not None:
            shutil.copyfile(src, self.evidence_dir / name)
        rel = f"evidence/{name}"
        label = f'<div class="muted">{_e(ev.label)}</div>'
        if ev.media_type.startswith("image/"):
            return f'<figure>{label}<a href="{rel}"><img src="{rel}" alt="{_e(ev.label)}" loading="lazy"></a></figure>'
        if ev.media_type.startswith("video/"):
            return f'<figure>{label}<video src="{rel}" controls preload="metadata"></video></figure>'
        if ev.media_type == "application/json" and src is not None:
            try:
                data = json.loads(src.read_text(encoding="utf-8", errors="replace"))
            except ValueError:
                data = None
            if isinstance(data, dict) and data.get("assay_network") == 1:
                return self.network(ev.label, data)
        if ev.media_type.startswith("text/") or ev.media_type in ("application/json", "application/xml"):
            text = src.read_text(encoding="utf-8", errors="replace")[:TEXT_LIMIT] if src is not None else "(missing)"
            opened = " open" if re.search(r"fail|error|network|console", ev.label, re.I) else ""
            return f'<details{opened}><summary>{_e(ev.label)}</summary><pre>{_e(text)}</pre></details>'
        return f'<div>{label}<a href="{rel}">{_e(name)}</a> <span class="muted">{_e(ev.media_type)}</span></div>'

    @staticmethod
    def _pretty(body) -> str:
        if body is None or body == "":
            return '<span class="muted">(no body)</span>'
        try:
            body = json.dumps(json.loads(body), indent=2, ensure_ascii=False)
        except (ValueError, TypeError):
            pass
        return f"<pre>{_e(body)}</pre>"

    @staticmethod
    def _headers(headers: dict) -> str:
        if not headers:
            return '<span class="muted">(none)</span>'
        rows = "".join(f"<tr><td>{_e(k)}</td><td>{_e(v)}</td></tr>" for k, v in sorted(headers.items()))
        return f'<table class="kv">{rows}</table>'

    def _request(self, r, opened=False) -> str:
        cls = "bad" if r["status"] >= 400 else "ok"
        path = urlsplit(r["url"])
        shown = (path.path or "/") + (f"?{path.query}" if path.query else "")
        return (f'<details class="req"{" open" if opened else ""}><summary><b>{_e(r["method"])}</b> '
                f'<span class="{cls}">{_e(r["status"])}</span> <span class="path">{_e(shown)}</span> '
                f'<span class="muted">step {_e(r["step"])} · {_e(r.get("duration") or "")}</span></summary>'
                f'<p class="muted path">{_e(r["url"])}</p>'
                f'<h5>Request headers</h5>{self._headers(r.get("request_headers"))}'
                f'<h5>Request body</h5>{self._pretty(r.get("request_body"))}'
                f'<h5>Response headers</h5>{self._headers(r.get("response_headers"))}'
                f'<h5>Response body</h5>{self._pretty(r.get("response_body"))}</details>')

    def network(self, label: str, data: dict) -> str:
        reqs = data.get("requests") or []
        failed = [r for r in reqs if r["status"] >= 400]
        by_step = {}
        for r in reqs:
            by_step.setdefault(r["step"], []).append(r)
        steps = "".join(f'<details><summary>Step {_e(s)} — {len(rs)} request(s)</summary>'
                        + "".join(self._request(r) for r in rs) + "</details>" for s, rs in sorted(by_step.items()))
        failed_html = (f'<details open><summary class="bad">Failed requests ({len(failed)})</summary>'
                       + "".join(self._request(r, opened=len(failed) <= 3) for r in failed) + "</details>") if failed else ""
        return (f'<div class="net"><h4>Network <span class="muted">{len(reqs)} requests · {len(failed)} failed · '
                f'secrets redacted</span></h4>{failed_html}'
                f'<details><summary>All requests by step</summary>{steps}</details></div>')

    def run(self, run) -> str:
        cls = "muted" if run.voided_at else VERDICT_CLASS.get(run.verdict, "muted")
        kind = '<span class="chip">trial</span>' if run.kind == "trial" else ""
        if run.voided_at:
            kind += f'<span class="chip">Void</span><span class="muted">{_e(run.void_reason or "")}</span>'
        label = "Data issue" if run.verdict == "data_issue" else (run.verdict or run.status)
        notes = "".join(f"<li>Step {s.step} data: {_e(s.data_note)}</li>" for s in run.steps if s.data_note)
        obs = "".join(f"<li>{_e(o)}</li>" for o in run.observations)
        images = [e for e in run.evidence if e.media_type.startswith("image/")]
        videos = [e for e in run.evidence if e.media_type.startswith("video/")]
        others = [e for e in run.evidence if e not in images and e not in videos]
        slides = "".join(self.evidence(e).replace("<figure>", f'<figure><span class="count">{i} / {len(images)}</span>', 1)
                         for i, e in enumerate(images, 1))
        return (f'<div class="run"><div class="row"><b class="{cls}">{_e(label)}</b>{kind}'
                f'<span>v{run.test_version} · {_e(run.environment)} · {_e(run.driver or run.method)} · '
                f'{_e(run.author)} · {_when(run.finished_at or run.created_at)}</span></div>'
                + "".join(f'<div class="muted">{_e(line)}</div>' for line in apps.where_lines(run.apps))
                + (f"<p><b>Actual:</b> {_e(run.actual)}</p>" if run.actual else "")
                + (f"<ul>{obs}</ul>" if obs else "")
                + (f"<ul>{notes}</ul>" if notes else "")
                + (f'<div class="carousel">{slides}</div>' if images else "")
                + "".join(self.evidence(e) for e in videos)
                + "".join(self.evidence(e) for e in others) + "</div>")

    def test(self, t, runs) -> str:
        steps = "".join(
            f"<tr><td>{i}</td><td>{_e(step_action(s))}</td><td>{_e(s.expected)}{self.quote(s.citation)}</td>"
            f'<td><span class="chip">{_e(s.basis)}</span></td></tr>' for i, s in enumerate(t.steps, 1))
        ref = " · ".join(x for x in (f"story {_e(t.story_ref)}" if t.story_ref else "",
                                     ("area " if len(t.areas) == 1 else "areas ") + _e(", ".join(t.areas))
                                     if t.areas else "") if x)
        approved = f"approved by {_e(t.approved_by)} {_when(t.approved_at)}" if t.approved_by else _e(t.status)
        runs_html = "".join(self.run(r) for r in runs) or '<p class="muted">No runs yet.</p>'
        counted = [r for r in runs if not r.voided_at]
        latest = counted[0] if counted else None
        verdict = latest.verdict if latest else None
        badge = (f'<span class="badge {VERDICT_CLASS.get(verdict, "muted")}">{_e("Data issue" if verdict == "data_issue" else (verdict or "no runs"))}'
                 f'{" (trial)" if latest and latest.kind == "trial" else ""}</span>')
        opened = " open" if VERDICT_CLASS.get(verdict) in ("bad", "warn") else ""
        return (f'<details class="test" id="{_e(t.key)}"{opened}><summary>{badge}<b>{_e(t.key)}</b>'
                f'<span>{_e(t.title)}</span><span class="chip">v{t.version}</span>'
                f'<span class="muted">{len(runs)} run(s){" · last " + _when(latest.finished_at or latest.created_at) if latest else ""}'
                f'</span></summary><div class="body"><p class="muted">{approved} · {ref}</p>'
                + (f"<p><b>Preconditions:</b> {_e(t.preconditions)}</p>" if t.preconditions else "")
                + f"<table><tr><th>#</th><th>Action</th><th>Expected</th><th>Basis</th></tr>{steps}</table>"
                + f"<h4>Runs</h4>{runs_html}</div></details>")


def _project_for_story(svc, story_key: str) -> str:
    from assay import config
    from assay.trackers.keys import JiraStyleKeys

    prefix = story_key.rsplit("-", 1)[0]
    if JiraStyleKeys("").at_start(story_key) == story_key:
        try:
            return svc.get_project(prefix).key
        except NotFound:
            pass
    else:  # not a PROJ-123 key (an Azure work item id): the story's session knows its project
        try:
            return svc.get_session(story_key, kind="story").project_key
        except (NotFound, Invalid):
            pass
        if "-" in story_key:  # an unusual Jira-style key keeps its old reading
            try:
                return svc.get_project(prefix).key
            except NotFound:
                pass
    active = config.load().get("active_project")
    if not active:
        raise Invalid(f"no project for story {story_key}; set the active project (assay project use KEY)")
    return active


def build(svc, scope: str, key: str) -> Path:
    if scope not in SCOPES:
        raise Invalid(f"report scope must be one of {list(SCOPES)}")
    slug = re.sub(r"[^A-Za-z0-9_.-]+", "-", f"{scope}-{key}")[:80]
    folder = paths.home() / "reports" / slug
    if folder.exists():
        shutil.rmtree(folder)
    b = _Builder(svc, folder)
    extra, title, project = "", "", ""

    if scope == "run":
        run = svc.get_run(key)
        test = svc.get_test(run.test_key, run.test_version)
        project, title = test.project_key, f"Run of {run.test_key} v{run.test_version}"
        body = b.test(test, [run]).replace('<details class="test"', '<details class="test" open', 1).replace(" open open", " open")
        counts = {"tests": 1, "runs": 1}
    else:
        if scope == "test":
            tests = [svc.get_test(key)]
            project, title = tests[0].project_key, f"Test {key}"
        elif scope == "story":
            project = _project_for_story(svc, key)
            tests = [t for t in svc.list_tests(project) if t.story_ref == key and t.status != "retired"]
            title = f"Story {key}"
        else:
            key = svc.live_area_key(key)  # a merged area's report is its target's
            area = svc.get_area(key)
            project, title = area.project_key, f"{area.name} ({area.key})"
            tests = [t for t in svc.list_tests(project, area=key) if t.status != "retired"]
            extra = _area_extras(svc, key)
        all_runs = {t.key: svc.list_runs(t.key, kind=None) for t in tests}
        order = {"bad": 0, "warn": 1, "muted": 2, "ok": 3}
        def _latest(t):
            counted = [r for r in all_runs[t.key] if not r.voided_at]
            return counted[0].verdict if counted else None
        tests = sorted(tests, key=lambda t: (order[VERDICT_CLASS.get(_latest(t), "muted")], t.key))
        body = "".join(b.test(t, all_runs[t.key]) for t in tests) or '<p class="muted">No tests yet.</p>'
        counts = {"tests": len(tests), "runs": sum(len(r) for r in all_runs.values())}
        extra = _summary_bar(tests, all_runs) + extra

    summary = " · ".join(f"{v} {k if v != 1 else k.rstrip('s')}" for k, v in counts.items())
    page = (f'<!doctype html><html lang="en"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width,initial-scale=1"><title>{_e(title)} — Assay report</title>'
            f"<style>{CSS}</style></head><body><main><h1>{_e(title)}</h1>"
            f'<p class="muted">Project {_e(project)} · {summary} · generated {_when(datetime.now())} by Assay</p>'
            f"{extra}<h2>Tests</h2>{body}</main></body></html>")
    out = folder / "index.html"
    out.write_text(page, encoding="utf-8")
    return out


def _summary_bar(tests, all_runs) -> str:
    tally = {"passed": 0, "failed": 0, "blocked": 0, "data issue": 0, "not run": 0, "trial only": 0}
    for t in tests:
        runs = [r for r in all_runs[t.key] if not r.voided_at]
        official = [r for r in runs if r.kind == "official"]
        if official:
            v = official[0].verdict
            tally["passed" if v == "pass" else "failed" if v == "fail" else "data issue" if v == "data_issue"
                  else "blocked"] += 1
        elif runs:
            tally["trial only"] += 1
        else:
            tally["not run"] += 1
    cls = {"passed": "ok", "failed": "bad", "blocked": "warn", "data issue": "warn"}
    return '<div class="bar">' + "".join(
        f'<div class="stat" title="{v} {_e(k)}"><b class="{cls.get(k, "")}">{v}</b>{_e(k)}</div>' for k, v in tally.items() if v or k in cls
    ) + "</div>"


def _area_extras(svc, area_key: str) -> str:
    cov = svc.coverage_area(area_key)
    rows = "".join(
        f"<tr><td>{_e(r['page'])}</td><td>{_e(r['control'])}</td><td>{_e(r['option'] or '—')}</td>"
        + (f'<td class="ok">{" ".join(_e(k) for k in r["tests"])}</td>' if r["tests"]
           else '<td class="bad">no test</td>') + "</tr>" for r in cov["rows"])
    covered = len(cov["rows"]) - len(cov["uncovered"])
    coverage = (f"<h2>Coverage <span class=\"muted\">{covered}/{len(cov['rows'])}</span></h2>"
                f"<table><tr><th>Page</th><th>Control</th><th>Option</th><th>Tests</th></tr>{rows}</table>"
                if cov["rows"] else '<h2>Coverage</h2><p class="muted">No control inventory yet — explore the area.</p>')
    review = svc.review_area(area_key)
    questions = "".join(f"<li>{_e(q['text'])}</li>" for q in review["questions"])
    pending = sum(len(v) for v in review["knowledge"].values()) + len(review["blocked"])
    return (coverage
            + (f"<h2>Open questions</h2><ul>{questions}</ul>" if questions else "")
            + (f'<p class="muted">{pending} proposed rule(s) wait for review: say “review the area”.</p>' if pending else ""))
