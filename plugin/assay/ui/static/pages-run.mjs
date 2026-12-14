// The run page (#/runs/ID[/step/N]): it opens in a tab of its own from every run link. Failures come first: the
// failure strip, then each version step with its status, expected and actual side by side, the rule it rests on and
// its evidence; failed steps start expanded. Below sit the run's other evidence and the bugs linked to it.
// Page HTML opens only as a tab of its own (the server refuses to frame it).
import { useEffect, useRef, useState } from "./vendor/htm-preact-standalone.mjs";
import { getText, fileUrl, post } from "./api.mjs";
import {
  html, enc, when, plural, useFetch, useGuard, Loading, Shell, openDialog, notify, verdictClass,
  ExportButton, kindOf, Shot,
} from "./components.mjs";
import { BugChip } from "./pages-bugs.mjs";
import { RefChip } from "./refs.mjs";

const TEXT_LIMIT = 2 * 1024 * 1024; // larger text evidence downloads instead of showing inline
const FAILING = ["assertion_failed", "mismatch", "error", "blocked", "missing_prerequisite"];

export function words(s) {
  if (s === "data_issue") return "Data issue";
  return String(s || "").replace(/_/g, " ");
}

export { kindOf, Shot };

function stepClass(status) {
  if (status === "passed") return "ok";
  if (FAILING.includes(status)) return status === "blocked" || status === "missing_prerequisite" ? "warn" : "bad";
  return "muted";
}

// ---- evidence ----

// (the screenshot thumbnail, `Shot`, and `kindOf` live in components.mjs, shared with the question evidence strips)

// ---- the screenshot carousel ----

const SWIPE_PX = 40;

// Every screenshot of the run, in step order (`none` last), then in evidence order, with its step and status.
export function carouselItems(d) {
  const by = d.evidence_by_step || {};
  const recorded = new Map(((d.run && d.run.steps) || []).map((s) => [s.step, s]));
  const items = [];
  const add = (list, step) => {
    const pages = list.filter((e) => e.kind === "page_html");
    for (const ev of list.filter((e) => e.media_type.startsWith("image/"))) {
      const rec = step === null ? null : recorded.get(step);
      items.push({ ev, step, rec: rec || null, page: pages[0] || null, vstep: step === null ? null : d.version_steps.find((v) => v.step === step) });
    }
  };
  for (const v of d.version_steps) add(by[String(v.step)] || [], v.step);
  add(by.none || [], null);
  return items;
}

export function Carousel({ items, start, total, project, requests, captures, onClose }) {
  const [at, setAt] = useState(Math.min(Math.max(start || 0, 0), items.length - 1));
  const [showRequests, setShowRequests] = useState(false);
  const closeRef = useRef(null);
  const touchX = useRef(null);
  const go = (delta) => setAt((i) => Math.min(Math.max(i + delta, 0), items.length - 1));
  useEffect(() => {
    const onKey = (e) => {
      if (e.key === "ArrowRight") go(1);
      else if (e.key === "ArrowLeft") go(-1);
      else if (e.key === "Escape") onClose();
    };
    document.addEventListener("keydown", onKey);
    if (closeRef.current && closeRef.current.focus) closeRef.current.focus();
    return () => document.removeEventListener("keydown", onKey);
  }, []);
  useEffect(() => setShowRequests(false), [at]);
  const item = items[at];
  if (!item) return null;
  const { ev, step, rec, vstep } = item;
  const status = rec ? rec.status : null;
  const rule = rec && rec.rule && rec.rule.basis === "rule" && (rec.rule.items || [])[0];
  const pageHtml = item.page;
  const k = step === null ? 0 : (requests[String(step)] || 0);
  const onTouchStart = (e) => { touchX.current = e.touches && e.touches[0] ? e.touches[0].clientX : null; };
  const onTouchEnd = (e) => {
    const t = e.changedTouches && e.changedTouches[0];
    if (touchX.current !== null && t) {
      const dx = t.clientX - touchX.current;
      if (Math.abs(dx) > SWIPE_PX) go(dx < 0 ? 1 : -1);
    }
    touchX.current = null;
  };
  return html`<div class="carousel" role="dialog" aria-modal="true" aria-label="Screenshots"
      onTouchStart=${onTouchStart} onTouchEnd=${onTouchEnd}>
    <div class="carousel-bar"><span class="muted small">Screenshot ${at + 1} of ${items.length}</span>
      <button type="button" class="btn" ref=${closeRef} onClick=${onClose}>Close</button></div>
    <div class="carousel-stage">
      <button type="button" class="btn" aria-label="Previous screenshot" disabled=${at === 0} onClick=${() => go(-1)}>‹</button>
      <img src=${fileUrl(`/api/evidence/${enc(ev.id)}`)} alt=${ev.label} />
      <button type="button" class="btn" aria-label="Next screenshot" disabled=${at === items.length - 1}
        onClick=${() => go(1)}>›</button>
    </div>
    <div class="carousel-caption">
      ${step === null ? html`<div><b>Other evidence</b> <span class="muted small">${ev.label}</span></div>` : html`
        <div><b>Step ${step} of ${total}</b>
          <span class=${"pill " + stepClass(status)}>${status ? words(status) : "not recorded"}</span>
          ${(rec && rec.action) || (vstep && vstep.action)}</div>
        <div class="sides">
          <div><div class="muted small">Expected</div><p class="body">${(rec && rec.expected) || (vstep && vstep.expected)}</p></div>
          <div><div class="muted small">Actual</div>
            <p class="body">${rec && rec.actual ? rec.actual : html`<span class="muted">—</span>`}</p></div>
        </div>
        <div class="step-links">
          ${pageHtml ? html`<a href=${fileUrl(`/api/evidence/${enc(pageHtml.id)}/view`)} target="_blank" rel="noopener">Page HTML ↗</a>` : null}
          ${k ? html`<button type="button" class="btn small" aria-expanded=${showRequests}
            onClick=${() => setShowRequests(!showRequests)}>Requests (${k})</button>` : null}
          ${rule ? html`<a href=${`#/p/${enc(project)}/knowledge/${enc(rule.item_id)}`} target="_blank" rel="noopener">Rule ↗</a>` : null}
        </div>
        ${showRequests ? html`<${StepRequests} step=${step} captures=${captures} />` : null}`}
    </div>
    <div class="dots">${items.map((it, i) => html`<button type="button" key=${it.ev.id}
      class=${`dot ${stepClass(it.rec ? it.rec.status : null)}${i === at ? " on" : ""}`}
      aria-label=${`Screenshot ${i + 1}${it.step === null ? "" : `, step ${it.step}`}`} aria-current=${i === at}
      onClick=${() => setAt(i)}></button>`)}</div>
  </div>`;
}

function Download({ ev }) {
  return html`<div><a href=${fileUrl(`/api/evidence/${enc(ev.id)}`)} download>${ev.label}</a>
    <span class="muted small">${ev.media_type} · ${Math.max(1, Math.round(ev.size_bytes / 1024))} KB</span></div>`;
}

// "step 8", or "step 6–8?" when the capture of the steps before it is missing.
function stepLabel(r) {
  const p = r.step_uncertain && r.possible_steps && r.possible_steps.length ? r.possible_steps : null;
  return p ? `step ${p[0]}–${p[p.length - 1]}?` : `step ${r.step}`;
}

function Request({ r, open }) {
  let path = r.url;
  try {
    const u = new URL(r.url);
    path = u.pathname + u.search;
  } catch (e) { /* keep the raw url */ }
  const body = (b) => {
    if (b === null || b === undefined || b === "") return html`<span class="muted">(no body)</span>`;
    try { return html`<pre>${JSON.stringify(JSON.parse(b), null, 2)}</pre>`; } catch (e) { return html`<pre>${String(b)}</pre>`; }
  };
  const headers = (h) => (h && Object.keys(h).length
    ? html`<table class="kv">${Object.keys(h).sort().map((k) => html`<tr key=${k}><td>${k}</td><td>${h[k]}</td></tr>`)}</table>`
    : html`<span class="muted">(none)</span>`);
  return html`<details class="req" open=${open}>
    <summary><b>${r.method}</b> <span class=${r.status >= 400 ? "bad" : "ok"}>${r.status}</span> <code>${path}</code>
      <span class="muted"> ${stepLabel(r)}${r.duration ? ` · ${r.duration}` : ""}</span></summary>
    <p class="muted small">${r.url}</p>
    <h5>Request headers</h5>${headers(r.request_headers)}
    <h5>Request body</h5>${body(r.request_body)}
    <h5>Response headers</h5>${headers(r.response_headers)}
    <h5>Response body</h5>${body(r.response_body)}
  </details>`;
}

function Network({ data }) {
  const reqs = data.requests || [];
  const failed = reqs.filter((r) => r.status >= 400);
  const bySteps = {};
  for (const r of reqs) (bySteps[r.step] = bySteps[r.step] || []).push(r);
  return html`<div class="net">
    <div><b>Network</b> <span class="muted">${plural(reqs.length, "request")} · ${failed.length} failed · secrets redacted</span></div>
    ${failed.length ? html`<div class="bad">Failed requests (${failed.length})</div>
      ${failed.map((r, i) => html`<${Request} key=${i} r=${r} open=${failed.length <= 3} />`)}` : null}
    <details><summary>All requests by step</summary>
      ${Object.keys(bySteps).sort((a, b) => Number(a) - Number(b)).map((s) => html`<details key=${s}>
        <summary>Step ${s} — ${plural(bySteps[s].length, "request")}</summary>
        ${bySteps[s].map((r, i) => html`<${Request} key=${i} r=${r} open=${false} />`)}</details>`)}
    </details>
  </div>`;
}

// Console output or a network capture, read as text when its section is open.
function TextEvidence({ ev, failed }) {
  const [open, setOpen] = useState(failed);
  const [text, setText] = useState(null);
  const [error, setError] = useState(null);
  useEffect(() => {
    if (!open || text !== null) return undefined;
    let live = true;
    getText(`/api/evidence/${enc(ev.id)}`).then((t) => live && setText(t), (e) => live && setError(e.message));
    return () => { live = false; };
  }, [open]);
  let content = html`<p class="muted">Loading…</p>`;
  if (error) content = html`<p class="error">${error}</p>`;
  else if (text !== null) {
    let net = null;
    if (ev.media_type === "application/json") {
      try {
        const parsed = JSON.parse(text);
        if (parsed && parsed.assay_network === 1) net = parsed;
      } catch (e) { net = null; }
    }
    content = net ? html`<${Network} data=${net} />` : html`<pre>${text}</pre>`;
  }
  return html`<details class="evidence" open=${open} onToggle=${(e) => setOpen(e.target.open)}>
    <summary>${ev.label} <span class="muted small">${kindOf(ev)}</span></summary>
    ${open ? content : null}
  </details>`;
}

function OtherEvidence({ ev, failed }) {
  return (ev.media_type.startsWith("text/") || ev.media_type === "application/json") && ev.size_bytes <= TEXT_LIMIT
    ? html`<${TextEvidence} ev=${ev} failed=${failed} />` : html`<${Download} ev=${ev} />`;
}

// ---- steps ----

// The requests the run's network captures hold for one step, read when the section is opened.
function StepRequests({ step, captures }) {
  const [found, setFound] = useState(null);
  useEffect(() => {
    let live = true;
    Promise.all(captures.map((ev) => getText(`/api/evidence/${enc(ev.id)}`).then((t) => {
      try { return (JSON.parse(t).requests || []).filter((r) => r.step === step); } catch (e) { return []; }
    }, () => []))).then((lists) => live && setFound(lists.flat()));
    return () => { live = false; };
  }, []);
  if (found === null) return html`<p class="muted">Loading…</p>`;
  return found.length ? html`<div>${found.map((r, i) => html`<${Request} key=${i} r=${r} open=${false} />`)}</div>`
    : html`<p class="muted">No requests recorded for this step.</p>`;
}

// One version step. `recorded` is the run's row for it, or undefined (the step was never recorded).
export function StepRow({ project, vstep, recorded, evidence, requests, captures, focus, onShot }) {
  const status = recorded ? recorded.status : null;
  const failed = FAILING.includes(status);
  const [open, setOpen] = useState(failed || status === "data_issue" || focus);
  const [showRequests, setShowRequests] = useState(false);
  const ref = useRef(null);
  useEffect(() => {
    if (focus && ref.current && ref.current.scrollIntoView) ref.current.scrollIntoView({ block: "start" });
  }, []);
  const shots = evidence.filter((e) => e.media_type.startsWith("image/"));
  const pages = evidence.filter((e) => e.kind === "page_html");
  const rest = evidence.filter((e) => !e.media_type.startsWith("image/") && e.kind !== "page_html");
  const rule = recorded ? recorded.rule : null;
  const expected = (recorded && recorded.expected) || vstep.expected;
  return html`<div class=${"step" + (failed ? " failed" : "")} id=${`step-${vstep.step}`} ref=${ref}>
    <button type="button" class="step-head" aria-expanded=${open} onClick=${() => setOpen(!open)}>
      <span class="step-n">${open ? "▾" : "▸"} Step ${vstep.step}</span>
      <span class="step-action">${(recorded && recorded.action) || vstep.action}</span>
      <span class=${"pill " + stepClass(status)}>${status ? words(status) : "not recorded"}</span>
    </button>
    ${open ? html`<div class="step-body">
      <div class="sides">
        <div><div class="muted small">Expected</div><p class="body">${expected}</p></div>
        <div><div class="muted small">Actual</div>
          <p class="body">${recorded && recorded.actual ? recorded.actual : html`<span class="muted">—</span>`}</p></div>
      </div>
      ${status === "missing_prerequisite" && recorded.credential_alias
        ? html`<p class="warn">missing credential <code>${recorded.credential_alias}</code> — set it, then run again.</p>` : null}
      ${recorded && recorded.reason ? html`<p><b>Reason:</b> ${recorded.reason}</p>` : null}
      ${recorded && recorded.data_note ? html`<p class="data-note"><b>Data used:</b> ${recorded.data_note}</p>` : null}
      ${rule ? html`<div class="small muted">${rule.basis === "rule"
        ? html`Rule: ${rule.citation || "cited knowledge"} ${(rule.items || []).map((it) => html`<${RefChip} key=${it.item_id}
            project=${project} r=${{ kind: "knowledge", id: it.item_id, version: it.version, title: "Rule" }} />`)}`
        : "Observed: written from what the app did, not from a rule."}</div>` : null}
      ${shots.length ? html`<div class="gallery">${shots.map((ev) => html`<${Shot} key=${ev.id} ev=${ev} onOpen=${onShot} />`)}</div>` : null}
      <div class="step-links">
        ${pages.map((ev) => html`<a key=${ev.id} href=${fileUrl(`/api/evidence/${enc(ev.id)}/view`)} target="_blank"
          rel="noopener">Page HTML ↗</a>`)}
        ${requests ? html`<button type="button" class="btn small" aria-expanded=${showRequests}
          onClick=${() => setShowRequests(!showRequests)}>Requests (${requests})</button>` : null}
      </div>
      ${showRequests ? html`<${StepRequests} step=${vstep.step} captures=${captures} />` : null}
      ${rest.map((ev) => html`<${OtherEvidence} key=${ev.id} ev=${ev} failed=${false} />`)}
    </div>` : null}
  </div>`;
}

export function FailureStrip({ text }) {
  return text ? html`<div class="failure-strip" role="alert">${text}</div>` : null;
}

// ---- linked bugs ----

function LinkBugsBody({ steps, close }) {
  const [text, setText] = useState("");
  const [step, setStep] = useState("");
  const [note, setNote] = useState("");
  const lines = text.split("\n").map((l) => l.trim()).filter(Boolean);
  const submit = (e) => {
    e.preventDefault();
    if (!lines.length) return;
    close({ add: lines, step: step.trim() ? Number(step) : null, note: note.trim() || null });
  };
  return html`<form onSubmit=${submit}>
    <h3>Link bugs to this run</h3>
    <label class="field">Tracker links or keys, one per line
      <textarea aria-label="Bugs to link" rows="4" value=${text} onInput=${(e) => setText(e.target.value)}></textarea></label>
    <label class="field">Step (optional, 1–${steps})
      <input aria-label="Step" type="number" min="1" max=${steps} value=${step}
             onInput=${(e) => setStep(e.target.value)} /></label>
    <label class="field">Note (optional)
      <input aria-label="Note" value=${note} onInput=${(e) => setNote(e.target.value)} /></label>
    <div class="dialog-buttons">
      <button type="button" class="btn" onClick=${() => close(null)}>Cancel</button>
      <button type="submit" class="btn primary" disabled=${!lines.length}>Link</button>
    </div>
  </form>`;
}

function outcome(r) {
  if (r.already_linked) return "already linked";
  return r.created ? "created" : "linked";
}

export function LinkedBugs({ project, runId, bugs, steps }) {
  const [busy, guard] = useGuard();
  const [results, setResults] = useState(null);
  const [latest, setLatest] = useState(null); // the list the last link or remove answered with
  useEffect(() => setLatest(null), [bugs]); // a fresh load of the run page wins over that answer
  const shown = latest || bugs;
  const link = guard(async () => {
    const v = await openDialog(LinkBugsBody, { steps });
    if (!v) return;
    const out = await post(`/api/runs/${enc(runId)}/bugs`, v);
    setResults(out.results || []);
    if (out.linked_bugs) setLatest(out.linked_bugs);
  });
  const remove = (b) => guard(async () => {
    const out = await post(`/api/runs/${enc(runId)}/bugs/remove`, { bug: b.key });
    if (out.linked_bugs) setLatest(out.linked_bugs);
    notify(`${b.key} unlinked from this run`);
  })();
  return html`<section class="linked-bugs"><h2>Linked bugs</h2>
    ${shown.length ? html`<ul class="plain">${shown.map((b) => html`<li key=${b.key}>
        <${BugChip} project=${project} bug=${b} /> ${b.summary}
        ${b.step ? html` <span class="muted small">· step ${b.step}</span>` : null}
        ${b.note ? html` <span class="muted small">· ${b.note}</span>` : null}
        ${b.manual ? html` <span class="muted small">· linked by hand</span>` : null}
        <button type="button" class="btn small" disabled=${busy} onClick=${() => remove(b)}>Remove</button></li>`)}</ul>`
      : html`<p class="muted">No bugs linked to this run.</p>`}
    <div class="actions"><button type="button" class="btn" disabled=${busy} onClick=${link}>Link bugs…</button></div>
    ${results ? html`<ul class="plain results">${results.map((r, i) => html`<li key=${i}><code>${r.input}</code> —
      ${outcome(r)}${r.bug ? html` <span class="muted small">(${r.bug})</span>` : null}</li>`)}</ul>`
      : null}
  </section>`;
}

// ---- the page ----

// Where each app of the run was: its address in the environment, the system (an app on the tester's own computer)
// or the kind of machine, and the driver. Same wording as assay/apps.py where_lines.
const OS_NAMES = { macos: "macOS", windows: "Windows", linux: "Linux" };
const MACHINE_WORDS = { local: "the tester's computer", "playwright-server": "a Playwright server",
                        cdp: "a browser or app over CDP", docker: "a Docker container" };
const DRIVER_NAMES = { mcp: "Playwright MCP", cli: "Playwright CLI", cdp: "CDP", peekaboo: "Peekaboo", flaui: "FlaUI" };
export function whereLines(apps) {
  return Object.keys(apps || {}).sort().map((app) => {
    const a = apps[app] || {};
    const address = a.url || ["build", "server"].filter((k) => a[k]).map((k) => `${k} ${a[k]}`).join(", ");
    const place = OS_NAMES[a.os] || MACHINE_WORDS[a.machine_kind] || a.machine_kind;
    return `${app}: ${[address, place, DRIVER_NAMES[a.driver] || a.driver].filter(Boolean).join(" · ")}`;
  });
}

function Header({ d, onView }) {
  const run = d.run;
  return html`<div>
    <div class="headline"><h1>${run.test_key} ${d.test_title}</h1>
      <b class=${verdictClass(run.verdict)}>${words(run.verdict || run.status)}</b></div>
    <div class="muted">v${run.test_version} · ${run.environment} · ${run.author} · ${when(run.finished_at || run.created_at)}
      ${run.execution_key ? html` · <a href=${`#/p/${enc(d.project)}/executions/${enc(run.execution_key)}`}>${run.execution_key}</a>`
        : ""}${run.kind === "trial" ? " · trial run" : ""}</div>
    ${whereLines(run.apps).map((line) => html`<div class="muted small">${line}</div>`)}
    ${d.run_level_only ? html`<div class="muted">No step failed: failed on run-level observations.</div>` : null}
    ${run.voided_at ? html`<div class="void-banner" role="note"><b>Void:</b> ${run.void_reason}${run.replaced_by
      ? html` · replaced by <a href=${`#/runs/${enc(run.replaced_by)}`} target="_blank" rel="noopener">run ${String(run.replaced_by).slice(0, 8)} ↗</a>` : null}</div>` : null}
    ${run.video === "unavailable" ? html`<div class="muted small">Video unavailable: ${run.video_reason}</div>` : null}
    <div class="actions">
      <${ExportButton} kind="run" id=${run.id} />
      ${onView ? html`<button type="button" class="btn" onClick=${onView}>View screenshots</button>` : null}
    </div>
  </div>`;
}

function RunBody({ d, step }) {
  const run = d.run;
  const failed = run.verdict === "fail" || run.verdict === "blocked";
  const recorded = new Map((run.steps || []).map((s) => [s.step, s]));
  const by = d.evidence_by_step || {};
  const items = carouselItems(d);
  const [viewer, setViewer] = useState(null); // the index the carousel opened at, or null while it is closed
  const viewStart = step ? Math.max(0, items.findIndex((i) => i.step === step)) : 0;
  const openShot = (ev) => setViewer(Math.max(0, items.findIndex((i) => i.ev.id === ev.id)));
  const all = Object.values(by).flat();
  const captures = all.filter((e) => e.kind === "network");
  const loose = by.none || [];
  const images = loose.filter((e) => e.media_type.startsWith("image/"));
  const videos = loose.filter((e) => e.media_type.startsWith("video/"));
  const pages = loose.filter((e) => e.kind === "page_html");
  const others = loose.filter((e) => !e.media_type.startsWith("image/") && !e.media_type.startsWith("video/")
                                      && e.kind !== "page_html");
  return html`<div class="run-page">
    <${Header} d=${d} onView=${items.length ? () => setViewer(viewStart) : null} />
    <${FailureStrip} text=${run.failure_summary} />
    ${run.actual ? html`<p><b>Actual:</b> ${run.actual}</p>` : null}
    ${run.observations && run.observations.length ? html`<ul>${run.observations.map((o, i) => html`<li key=${i}>${o}</li>`)}</ul>` : null}
    <h2>Steps</h2>
    ${d.version_steps.map((v) => html`<${StepRow} key=${v.step} project=${d.project} vstep=${v} recorded=${recorded.get(v.step)}
      evidence=${by[String(v.step)] || []} requests=${(d.requests_by_step || {})[String(v.step)] || 0}
      captures=${captures} focus=${step === v.step} onShot=${openShot} />`)}
    ${loose.length ? html`<h2>Other evidence</h2>` : null}
    ${images.length ? html`<div class="gallery">${images.map((ev) => html`<${Shot} key=${ev.id} ev=${ev} onOpen=${openShot} />`)}</div>` : null}
    ${pages.map((ev) => html`<div key=${ev.id}><a href=${fileUrl(`/api/evidence/${enc(ev.id)}/view`)} target="_blank"
      rel="noopener">Page HTML ↗</a> <span class="muted small">${ev.label}</span></div>`)}
    ${videos.map((ev) => html`<figure key=${ev.id} class="video"><figcaption class="muted small">Video · ${ev.label}
        </figcaption><video src=${fileUrl(`/api/evidence/${enc(ev.id)}`)} controls preload="metadata"></video></figure>`)}
    ${others.map((ev) => html`<${OtherEvidence} key=${ev.id} ev=${ev} failed=${failed} />`)}
    ${!all.length ? html`<p class="muted">This run has no evidence.</p>` : null}
    <${LinkedBugs} project=${d.project} runId=${run.id} bugs=${d.linked_bugs || []} steps=${d.version_steps.length} />
    ${viewer !== null ? html`<${Carousel} items=${items} start=${viewer} total=${d.version_steps.length} project=${d.project}
      requests=${d.requests_by_step || {}} captures=${captures} onClose=${() => setViewer(null)} />` : null}
  </div>`;
}

export function RunPage({ runId, step }) {
  const state = useFetch(`/api/runs/${enc(runId)}`);
  const d = state.data;
  return html`<${Shell} project=${d ? d.project : null}>
    <${Loading} state=${state}>${d ? html`<${RunBody} d=${d} step=${step ? Number(step) : null} />` : null}<//>
  <//>`;
}

// ---- the summary row of a run, used by the executions list ----

const COUNT_ORDER = ["passed", "assertion_failed", "mismatch", "error", "blocked", "missing_prerequisite", "data_issue",
                     "skipped", "not_run"];

// Verdict, the failure summary, the step-status counts and a link to the run page (a new tab). `summary` is the
// list payload's {verdict, status, failure_summary, step_counts}; step_counts is {} for a run with no recorded steps.
// Verdicts that differ from what the test expects; every one is marked wherever a run or its result is listed.
export const DIFFERING = ["fail", "blocked", "mismatch", "not_runnable", "data_issue"];
export const differs = (verdict) => DIFFERING.includes(verdict);
export function DiffersMarker({ verdict }) {
  return differs(verdict) ? html`<span class="pill differs" title="This run differs from the expected result">⚠ differs</span> ` : null;
}

export function RunSummary({ runId, summary, label }) {
  const run = summary || null;
  const n = (run && run.step_counts) || {};
  const parts = COUNT_ORDER.filter((k) => n[k]).map((k) => html`<span class=${stepClass(k)}>${n[k]} ${words(k)}</span>`);
  return html`<div class=${"runsum" + (run && run.voided ? " void" : "")}>
    ${label ? html`<b>${label}</b> ` : null}
    ${run && run.voided ? html`<span class="pill grey">void</span> <span class="muted small">${run.void_reason}</span> ` : null}
    ${run ? html`<b class=${verdictClass(run.verdict)}>${words(run.verdict || run.status)}</b>` : null}
    ${run && run.failure_summary ? html` <span class="bad">${run.failure_summary}</span>` : null}
    <div class="muted small">${parts.length ? parts.reduce((acc, p, i) => (i ? [...acc, " · ", p] : [p]), [])
      : "no steps recorded"}
      <a href=${`#/runs/${enc(runId)}`} target="_blank" rel="noopener">Open run ↗</a></div>
  </div>`;
}
