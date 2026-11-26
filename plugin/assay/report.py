"""A static HTML report of tests, runs and evidence: one folder (index.html + evidence/) under ~/.assay/reports.

Local only: evidence comes from internal apps, so the report is never published. Everything from the app,
the tracker or observations is HTML-escaped; the page has no scripts."""
from __future__ import annotations

import html
import mimetypes
import re
import shutil
from datetime import datetime
from pathlib import Path

from assay import paths
from assay.errors import Invalid, NotFound

SCOPES = ("area", "story", "test", "run")
TEXT_LIMIT = 200_000
VERDICT_CLASS = {"pass": "ok", "runnable": "ok", "fail": "bad", "mismatch": "bad", "blocked": "warn",
                 "not_runnable": "warn", None: "muted"}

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
        src = Path(ev.path)
        if src.exists():
            shutil.copyfile(src, self.evidence_dir / name)
        rel = f"evidence/{name}"
        label = f'<div class="muted">{_e(ev.label)}</div>'
        if ev.media_type.startswith("image/"):
            return f'<figure>{label}<a href="{rel}"><img src="{rel}" alt="{_e(ev.label)}" loading="lazy"></a></figure>'
        if ev.media_type.startswith("video/"):
            return f'<figure>{label}<video src="{rel}" controls preload="metadata"></video></figure>'
        if ev.media_type.startswith("text/") or ev.media_type in ("application/json", "application/xml"):
            text = src.read_text(encoding="utf-8", errors="replace")[:TEXT_LIMIT] if src.exists() else "(missing)"
            opened = " open" if re.search(r"fail|error|network|console", ev.label, re.I) else ""
            return f'<details{opened}><summary>{_e(ev.label)}</summary><pre>{_e(text)}</pre></details>'
        return f'<div>{label}<a href="{rel}">{_e(name)}</a> <span class="muted">{_e(ev.media_type)}</span></div>'

    def run(self, run) -> str:
        cls = VERDICT_CLASS.get(run.verdict, "muted")
        kind = '<span class="chip">trial</span>' if run.kind == "trial" else ""
        obs = "".join(f"<li>{_e(o)}</li>" for o in run.observations)
        images = [e for e in run.evidence if e.media_type.startswith(("image/", "video/"))]
        others = [e for e in run.evidence if e not in images]
        return (f'<div class="run"><div class="row"><b class="{cls}">{_e(run.verdict or run.status)}</b>{kind}'
                f'<span>v{run.test_version} · {_e(run.environment)} · {_e(run.driver or run.method)} · '
                f'{_e(run.author)} · {_when(run.finished_at or run.created_at)}</span></div>'
                + (f"<p><b>Actual:</b> {_e(run.actual)}</p>" if run.actual else "")
                + (f"<ul>{obs}</ul>" if obs else "")
                + (f'<div class="evidence">{"".join(self.evidence(e) for e in images)}</div>' if images else "")
                + "".join(self.evidence(e) for e in others) + "</div>")

    def test(self, t, runs) -> str:
        steps = "".join(
            f"<tr><td>{i}</td><td>{_e(s.action)}</td><td>{_e(s.expected)}{self.quote(s.citation)}</td>"
            f'<td><span class="chip">{_e(s.basis)}</span></td></tr>' for i, s in enumerate(t.steps, 1))
        ref = " · ".join(x for x in (f"story {_e(t.story_ref)}" if t.story_ref else "",
                                     f"area {_e(t.area_ref)}" if t.area_ref else "") if x)
        approved = f"approved by {_e(t.approved_by)} {_when(t.approved_at)}" if t.approved_by else _e(t.status)
        runs_html = "".join(self.run(r) for r in runs) or '<p class="muted">No runs yet.</p>'
        return (f'<section class="card" id="{_e(t.key)}"><div class="row"><h3>{_e(t.key)} {_e(t.title)}</h3>'
                f'<span class="chip">v{t.version}</span><span class="muted">{approved}</span>'
                f'<span class="muted">{ref}</span></div>'
                + (f"<p><b>Preconditions:</b> {_e(t.preconditions)}</p>" if t.preconditions else "")
                + f"<table><tr><th>#</th><th>Action</th><th>Expected</th><th>Basis</th></tr>{steps}</table>"
                + f"<h4>Runs</h4>{runs_html}</section>")


def _project_for_story(svc, story_key: str) -> str:
    prefix = story_key.rsplit("-", 1)[0]
    try:
        return svc.get_project(prefix).key
    except NotFound:
        from assay import config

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
        body = b.test(test, [run])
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
            area = svc.get_area(key)
            project, title = area.project_key, f"{area.name} ({area.key})"
            tests = [t for t in svc.list_tests(project, area=key) if t.status != "retired"]
            extra = _area_extras(svc, key)
        all_runs = {t.key: svc.list_runs(t.key, kind=None) for t in tests}
        body = "".join(b.test(t, all_runs[t.key]) for t in tests) or '<p class="muted">No tests yet.</p>'
        counts = {"tests": len(tests), "runs": sum(len(r) for r in all_runs.values())}

    summary = " · ".join(f"{v} {k if v != 1 else k.rstrip('s')}" for k, v in counts.items())
    page = (f'<!doctype html><html lang="en"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width,initial-scale=1"><title>{_e(title)} — Assay report</title>'
            f"<style>{CSS}</style></head><body><main><h1>{_e(title)}</h1>"
            f'<p class="muted">Project {_e(project)} · {summary} · generated {_when(datetime.now())} by Assay</p>'
            f"{extra}<h2>Tests</h2>{body}</main></body></html>")
    out = folder / "index.html"
    out.write_text(page, encoding="utf-8")
    return out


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
