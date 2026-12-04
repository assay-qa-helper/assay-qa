// Executions: the list, one execution (first pass against final, its reruns, per-test results) and the run view
// (steps with screenshots, the video, console and network for failures). The UI never runs, reruns or approves an
// execution: it copies the chat line instead.
import { useEffect, useState } from "./vendor/htm-preact-standalone.mjs";
import { getText, fileUrl, query } from "./api.mjs";
import {
  html, enc, when, plural, useFetch, useProject, useGuard, Loading, copyRunCommand, copyLine, countLine,
  verdictClass, openDialog, copyText,
} from "./components.mjs";
import { BugChips } from "./pages-bugs.mjs";

const TEXT_LIMIT = 2 * 1024 * 1024; // larger text evidence downloads instead of showing inline

function VerdictText({ verdict, from }) {
  const label = !verdict || verdict === "not_run" ? "not run" : verdict.replace(/_/g, " ");
  return html`<span class=${verdictClass(verdict)}>${label}</span>${from ? html` <span class="muted">· ${from}</span>` : null}`;
}

// ---- #/p/KEY/executions ----

export function ExecutionsPage({ project }) {
  const [status, setStatus] = useState("");
  const state = useFetch(`/api/p/${enc(project)}/executions?${query({ status })}`);
  const list = state.data ? state.data.executions : [];
  return html`<div>
    <div class="headline"><h1>Executions</h1></div>
    <p class="muted">Executions start in Claude Code ("run plan … on …"); here you read their results.</p>
    <div class="filters">
      <label class="filter">Status <select aria-label="Status" value=${status} onChange=${(e) => setStatus(e.target.value)}>
        <option value="">any</option><option value="open">open</option><option value="finished">finished</option>
      </select></label>
    </div>
    <${Loading} state=${state}>
      ${list.length ? html`<table class="tbl">
        <thead><tr><th>Execution</th><th>Title</th><th>Environment</th><th>Status</th><th>First pass</th><th>Final</th>
          <th>Started</th></tr></thead>
        <tbody>${list.map((e) => html`<tr key=${e.key}>
          <td><a href=${`#/p/${enc(project)}/executions/${enc(e.key)}`}><b>${e.key}</b></a>
            ${e.parent_key ? html`<div class="muted small">rerun of ${e.parent_key}</div>` : null}</td>
          <td>${e.title}</td>
          <td>${e.environment}</td>
          <td class=${e.status === "open" ? "warn" : ""}>${e.status}</td>
          <td>${countLine(e.items.map((i) => (e.parent_key ? i.verdict : i.first_verdict)))}</td>
          <td>${e.parent_key ? html`<span class="muted">—</span>` : countLine(e.items.map((i) => i.final_verdict))}</td>
          <td class="muted">${when(e.created_at)}</td>
        </tr>`)}</tbody>
      </table>` : html`<p class="muted">No executions${status ? ` ${status}` : ""} yet.</p>`}
    <//>
    <${TrialRounds} project=${project} />
  </div>`;
}

// Trial runs: drafts tried before approval ("explore and test"). They are not executions and count for no result;
// each opens in place with its evidence.
export function TrialRunList({ project, runs, showTest = true }) {
  const [open, setOpen] = useState(null);
  return html`<table class="tbl">
    <thead><tr>${showTest ? html`<th>Test</th><th>Title</th>` : null}<th>Version</th><th>Verdict</th>
      <th>Environment</th><th>Evidence</th><th>When</th><th></th></tr></thead>
    <tbody>${runs.map((r) => html`
      <tr key=${r.id || r.test_key}>
        ${showTest ? html`<td><a href=${`#/p/${enc(project)}/tests/${enc(r.test_key)}`}>${r.test_key}</a></td>
          <td>${r.title}</td>` : null}
        <td>v${r.test_version}</td><td><${VerdictText} verdict=${r.verdict || r.status} />${r.tries > 1
          ? html` <span class="muted small">· tried ${r.tries}×</span>` : null}<${BugChips} project=${project}
          bugs=${r.bugs} /></td>
        <td>${r.environment}</td><td>${r.evidence || "—"}</td>
        <td class="muted">${r.id ? when(r.finished_at || r.created_at) : "—"}</td>
        <td>${r.id ? html`<button type="button" class="btn small" onClick=${() => setOpen(open === r.id ? null : r.id)}>
          ${open === r.id ? "Hide" : "Show"}</button>` : null}</td>
      </tr>
      ${r.id && open === r.id ? html`<tr key=${r.id + "-view"}><td colspan=${showTest ? 8 : 6}>
        <${RunView} runId=${r.id} /></td></tr>` : null}`)}</tbody>
  </table>`;
}

const TRIAL_WORDS = [["runnable", "runnable"], ["mismatch", "mismatch"], ["not_runnable", "not runnable"],
                     ["unfinished", "unfinished"], ["not_run", "not run yet"]];

function TrialCounts({ verdicts }) {
  const parts = TRIAL_WORDS.filter(([k]) => verdicts[k]).map(([k, label]) => html`<span class=${verdictClass(k)}>
    ${verdicts[k]} ${label}</span>`);
  return parts.length ? parts.reduce((acc, x, i) => (i ? [...acc, " · ", x] : [x]), []) : html`<span class="muted">—</span>`;
}

const TRIAL_LEGEND = "Trial verdicts: runnable — the draft ran as written; mismatch — the app did something else; "
  + "not runnable — it could not be run. A trial round is no execution: drafts tried before approval count for no result.";

// A round started for its drafts names who started it; older runs without a round are only grouped by time.
function roundLabel(r) {
  return r.kind === "round" ? `${r.id} · trial round · started by ${r.author}`
    : `older trial runs, grouped by time · first by ${r.author}`;
}

// Trial rounds: one per "explore and test" pass (the drafts tried one after another on one environment).
function TrialRounds({ project }) {
  const state = useFetch(`/api/p/${enc(project)}/trial-rounds`);
  const d = state.data;
  return html`<div>
    <h2>Trial rounds</h2>
    <p class="muted">${TRIAL_LEGEND}</p>
    <${Loading} state=${state}>${d ? (d.rounds.length ? html`<table class="tbl">
        <thead><tr><th>Round</th><th>Environment</th><th>Tests</th><th>Verdicts</th><th>Started</th></tr></thead>
        <tbody>${d.rounds.map((r) => html`<tr key=${r.id}>
          <td><a href=${`#/p/${enc(project)}/executions/trial/${enc(r.id)}`}><b>${r.goal || `Trial · ${when(r.started_at)}`}</b></a>
            <div class="muted small">${roundLabel(r)}</div></td>
          <td>${r.environment}</td><td>${r.tests}</td><td><${TrialCounts} verdicts=${r.verdicts} /></td>
          <td class="muted">${when(r.started_at)}</td></tr>`)}</tbody></table>`
      : html`<p class="muted">No trial rounds yet.</p>`) : null}<//>
  </div>`;
}

// ---- #/p/KEY/executions/trial/R ----

export function TrialRoundPage({ project, roundId }) {
  const state = useFetch(`/api/p/${enc(project)}/trial-rounds/${enc(roundId)}`);
  const d = state.data;
  if (!d) return html`<${Loading} state=${state} />`;
  const r = d.round;
  return html`<div class="detail">
    <div class="muted crumbs"><a href=${`#/p/${enc(project)}/executions`}>Executions</a> › Trial round</div>
    <div class="headline"><h1>${r.goal || `Trial · ${when(r.started_at)}`}</h1>
      <span class="muted">${roundLabel(r)} · ${r.environment} · ${when(r.started_at)}${r.status === "open" ? " · open"
        : ` – ${when(r.finished_at)}`}</span></div>
    <p><${TrialCounts} verdicts=${r.verdicts} /> <span class="muted">· ${plural(r.tests, "test")}</span></p>
    <p class="muted small">${TRIAL_LEGEND}</p>
    <${TrialRunList} project=${project} runs=${d.runs} />
  </div>`;
}

// ---- evidence ----

function kindOf(ev) {
  if (ev.media_type.startsWith("image/")) return "image";
  if (ev.media_type.startsWith("video/")) return "video";
  if (/console/i.test(ev.label)) return "console";
  if (/network|har\b|requests/i.test(ev.label)) return "network";
  return "file";
}

function EvidenceCounts({ evidence }) {
  if (!evidence.length) return html`<span class="muted">—</span>`;
  const n = {};
  for (const ev of evidence) n[kindOf(ev)] = (n[kindOf(ev)] || 0) + 1;
  const parts = [];
  if (n.image) parts.push(html`<span title="screenshots">📷 ${n.image}</span>`);
  if (n.video) parts.push(html`<span title="video">🎞${n.video > 1 ? ` ${n.video}` : ""}</span>`);
  for (const k of ["console", "network", "file"]) if (n[k]) parts.push(`${k} ${n[k]}`);
  return parts.reduce((acc, p, i) => (i ? [...acc, " · ", p] : [p]), []);
}

function stepOf(label) {
  const m = /^\s*step\s*(\d+)/i.exec(label || "");
  return m ? Number(m[1]) : null;
}

function Shot({ ev }) {
  const src = fileUrl(`/api/evidence/${enc(ev.id)}`);
  return html`<figure class="shot"><a href=${src} target="_blank" rel="noopener">
    <img src=${src} alt=${ev.label} loading="lazy" /></a><figcaption class="muted small">${ev.label}</figcaption></figure>`;
}

function Download({ ev }) {
  return html`<div><a href=${fileUrl(`/api/evidence/${enc(ev.id)}`)} download>${ev.label}</a>
    <span class="muted small">${ev.media_type} · ${Math.max(1, Math.round(ev.size_bytes / 1024))} KB</span></div>`;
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
      <span class="muted"> step ${r.step}${r.duration ? ` · ${r.duration}` : ""}</span></summary>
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

// ---- the run view ----

export function RunView({ runId }) {
  const state = useFetch(`/api/runs/${enc(runId)}`);
  const run = state.data ? state.data.run : null;
  const version = useFetch(`/api/tests/${enc(run ? run.test_key : "")}/versions/${run ? run.test_version : 0}`, !!run);
  if (!run) return html`<${Loading} state=${state} />`;
  const steps = version.data ? version.data.test.steps : [];
  const evidence = run.evidence || [];
  const images = evidence.filter((e) => kindOf(e) === "image");
  const videos = evidence.filter((e) => kindOf(e) === "video");
  const others = evidence.filter((e) => kindOf(e) !== "image" && kindOf(e) !== "video");
  const byStep = {};
  for (const ev of images) {
    const n = stepOf(ev.label);
    if (n !== null && n >= 1 && n <= steps.length) (byStep[n] = byStep[n] || []).push(ev);
  }
  const loose = images.filter((ev) => !Object.values(byStep).some((list) => list.includes(ev)));
  const failed = run.verdict === "fail" || run.verdict === "blocked";
  return html`<div class="run">
    <div class="row"><b class=${verdictClass(run.verdict)}>${run.verdict || run.status}</b>
      <span class="muted">v${run.test_version} · ${run.environment} · ${run.driver || run.method} · ${run.author} ·
        ${when(run.finished_at || run.created_at)}</span></div>
    ${run.actual ? html`<p><b>Actual:</b> ${run.actual}</p>` : null}
    ${run.observations && run.observations.length ? html`<ul>${run.observations.map((o, i) => html`<li key=${i}>${o}</li>`)}</ul>` : null}
    ${steps.length ? html`<table class="tbl steps">
      <thead><tr><th>#</th><th>Action</th><th>Expected</th><th>Screenshot</th></tr></thead>
      <tbody>${steps.map((s, i) => html`<tr key=${i}>
        <td>${i + 1}</td><td>${s.action}</td><td>${s.expected}</td>
        <td>${(byStep[i + 1] || []).map((ev) => html`<${Shot} key=${ev.id} ev=${ev} />`)}
          ${byStep[i + 1] ? null : html`<span class="muted">—</span>`}</td>
      </tr>`)}</tbody>
    </table>` : null}
    ${loose.length ? html`<div class="gallery">${loose.map((ev) => html`<${Shot} key=${ev.id} ev=${ev} />`)}</div>` : null}
    ${videos.map((ev) => html`<figure key=${ev.id} class="video"><figcaption class="muted small">Video · ${ev.label}
        </figcaption>
      <video src=${fileUrl(`/api/evidence/${enc(ev.id)}`)} controls preload="metadata"></video></figure>`)}
    ${others.map((ev) => (ev.media_type.startsWith("text/") || ev.media_type === "application/json") && ev.size_bytes <= TEXT_LIMIT
      ? html`<${TextEvidence} key=${ev.id} ev=${ev} failed=${failed} />`
      : html`<${Download} key=${ev.id} ev=${ev} />`)}
    ${!evidence.length ? html`<p class="muted">This run has no evidence.</p>` : null}
  </div>`;
}

// Every run of one test in this execution and its reruns, newest last; the newest opens first.
function RunsOfTest({ runs }) {
  const [current, setCurrent] = useState(runs.length ? runs[runs.length - 1].id : null);
  if (!runs.length) return html`<p class="muted">Not run yet.</p>`;
  return html`<div>
    ${runs.length > 1 ? html`<div class="tabbar" role="tablist">${runs.map((r) => html`<button type="button" key=${r.id}
        role="tab" aria-selected=${r.id === current} class=${"btn small" + (r.id === current ? " on" : "")}
        onClick=${() => setCurrent(r.id)}>${r.label}</button>`)}</div>` : null}
    <${RunView} key=${current} runId=${current} />
  </div>`;
}

// ---- #/p/KEY/executions/E ----

// "Rerun…": pick tests of the round (failed and blocked ticked to start) and an environment; copies the chat line
// "rerun K1 K2 from E on <env>". The rerun itself starts, and is approved, in Claude Code.
function RerunBody({ round, items, titles, environments, close }) {
  const [ticked, setTicked] = useState(() => new Set(items.filter((i) => i.final_verdict === "fail"
                                                                    || i.final_verdict === "blocked").map((i) => i.test_key)));
  const [env, setEnv] = useState(environments[0] || "");
  const [copied, setCopied] = useState(null);
  const keys = items.map((i) => i.test_key).filter((k) => ticked.has(k));
  const line = `rerun ${keys.join(" ")} from ${round} on ${env.trim() || "<environment>"}`;
  const toggle = (key) => {
    const next = new Set(ticked);
    if (next.has(key)) next.delete(key); else next.add(key);
    setTicked(next);
    setCopied(null);
  };
  const submit = async (e) => {
    e.preventDefault();
    if (keys.length && env.trim()) setCopied(await copyText(line));
  };
  return html`<form onSubmit=${submit}>
    <h3>Rerun tests of ${round}</h3>
    <p class="muted">Tick the tests to rerun, then paste the line into Claude Code; the rerun starts and is approved there.</p>
    <div class="choices">${items.map((i) => html`<label key=${i.test_key} class="choice">
      <input type="checkbox" aria-label=${"Rerun " + i.test_key} checked=${ticked.has(i.test_key)}
             onChange=${() => toggle(i.test_key)} />
      <span><b>${i.test_key}</b> ${titles[i.test_key] || ""} <${VerdictText} verdict=${i.final_verdict} /></span>
    </label>`)}</div>
    <label class="field">Environment
      ${environments.length
        ? html`<select value=${env} onChange=${(e) => { setEnv(e.target.value); setCopied(null); }}>
            ${environments.map((x) => html`<option key=${x} value=${x}>${x}</option>`)}</select>`
        : html`<input value=${env} onInput=${(e) => { setEnv(e.target.value); setCopied(null); }} />`}
    </label>
    <input class="command" readonly value=${line} onFocus=${(e) => e.target.select()} />
    ${copied === true ? html`<p class="ok">Copied.</p>` : null}
    ${copied === false ? html`<p class="warn">Copying is blocked here; select the line above and copy it.</p>` : null}
    <div class="dialog-buttons">
      <button type="button" class="btn" onClick=${() => close(null)}>Close</button>
      <button type="submit" class="btn primary" disabled=${!keys.length || !env.trim()}>Copy</button>
    </div>
  </form>`;
}

export function ExecutionDetailPage({ project, execKey }) {
  const { environments } = useProject();
  const state = useFetch(`/api/executions/${enc(execKey)}`);
  // A rerun's page reads its round (the top-level execution) for the round's final results and tests.
  const parentKey = state.data ? state.data.execution.parent_key : null;
  const parent = useFetch(`/api/executions/${enc(parentKey || "")}`, !!parentKey);
  const [busy, guard] = useGuard();
  const [open, setOpen] = useState(null);
  const d = state.data;
  if (!d) return html`<${Loading} state=${state} />`;
  const e = d.execution;
  const top = !e.parent_key;
  const reruns = d.reruns || [];
  const evidenceOf = (ids) => ids.flatMap((id) => d.evidence[id] || []);
  // Each bug once, from any of the test's runs here: the tracker issue when filed, else the draft.
  const bugsOf = (ids) => [...new Map(ids.flatMap((id) => (d.bugs || {})[id] || []).map((b) => [b.key, b])).values()];

  const rows = e.items.map((item) => {
    const runs = item.run_ids.map((id, i) => ({ id, label: `${e.key} · run ${i + 1}` }));
    let change = item.version_changed ? { ...item.version_changed, in: e.key } : null;
    let from = null;
    for (const sub of reruns) {
      const si = sub.items.find((x) => x.test_key === item.test_key);
      if (!si) continue;
      si.run_ids.forEach((id, i) => runs.push({ id, label: `${sub.key} · run ${i + 1}` }));
      if (si.version_changed) change = { ...si.version_changed, in: sub.key };
      if (si.verdict !== "not_run") from = sub.key;
    }
    return { item, runs, change, from };
  });
  const finals = e.items.map((i) => i.final_verdict);
  const roundData = top ? d : (parent.data || null);
  const roundItems = roundData ? roundData.execution.items : [];
  const failures = roundItems.some((i) => i.final_verdict === "fail" || i.final_verdict === "blocked");
  const allFromPlans = e.plan_keys.length && e.items.every((i) => i.from_plan);
  const subject = allFromPlans ? `plan ${e.plan_keys.join(" ")}` : `tests ${e.items.map((i) => i.test_key).join(" ")}`;
  const envs = [e.environment, ...(environments || []).filter((x) => x !== e.environment)];
  const rerunOf = e.parent_key || e.key;
  const toggle = (key) => setOpen(open === key ? null : key);
  const cols = top ? 7 : 6;

  return html`<div class="detail">
    <div class="muted crumbs"><a href=${`#/p/${enc(project)}/executions`}>Executions</a> ›
      ${e.parent_key ? html`<a href=${`#/p/${enc(project)}/executions/${enc(e.parent_key)}`}>${e.parent_key}</a> › ` : null}${e.key}</div>
    <div class="headline">
      <h1>${e.title} <span class="muted">· ${e.environment}</span></h1>
      <span class=${"pill" + (e.status === "open" ? " warn" : "")}>${e.status}</span>
    </div>
    <div class="actions">
      <button type="button" class="btn" disabled=${busy || !failures}
        title=${roundData && !failures ? "Nothing in the round failed or was blocked" : ""}
        onClick=${guard(() => copyLine({ title: "Copy rerun command", line: `rerun the failures of ${rerunOf}`,
                                         note: "Paste it into Claude Code: it reruns the failed and blocked tests as a sub-execution, approved there." }))}>
        Copy rerun command</button>
      <button type="button" class="btn" disabled=${busy || !roundItems.length}
        onClick=${guard(() => openDialog(RerunBody, { round: rerunOf, items: roundItems, titles: roundData.titles,
                                                      environments: envs }))}>Rerun…</button>
      <button type="button" class="btn" disabled=${busy || !e.items.length}
        onClick=${guard(() => copyRunCommand(subject, envs))}>Copy run command</button>
    </div>
    <div class="muted line">
      ${e.parent_key ? html`Rerun of <a href=${`#/p/${enc(project)}/executions/${enc(e.parent_key)}`}>${e.parent_key}</a> · ` : null}
      ${e.plan_keys.length ? html`From plan ${e.plan_keys.map((k, i) => html`${i ? ", " : ""}<a key=${k}
          href=${`#/p/${enc(project)}/plans/${enc(k)}`}>${k}</a>`)} · ` : null}
      ${plural(e.items.length, "test")} · started by ${e.created_by} ${when(e.created_at)}
      ${e.finished_at ? ` · finished ${when(e.finished_at)}` : ""}
    </div>
    <div class="card standing">
      ${top ? html`<div><b>First pass</b>: ${countLine(e.items.map((i) => i.first_verdict))}</div>
        <div><b>Final</b>: ${countLine(finals)}</div>`
        : html`<div><b>Results</b>: ${countLine(e.items.map((i) => i.verdict))}</div>`}
      ${top ? html`<div class="muted">Reruns: ${reruns.length ? reruns.map((r, i) => html`${i ? ", " : ""}<a key=${r.key}
          href=${`#/p/${enc(project)}/executions/${enc(r.key)}`}>${r.key}</a> (${r.environment}, ${r.status})`) : "none"}</div>` : null}
    </div>
    <table class="tbl exec">
      <thead><tr><th>Test</th><th>Version</th>
        ${top ? html`<th>First (${e.key})</th><th>Final</th>` : html`<th>Result</th>`}
        <th>Evidence</th><th>Bugs</th><th></th></tr></thead>
      <tbody>${rows.map(({ item, runs, change, from }) => html`
        <tr key=${item.test_key} class=${"clickable" + (open === item.test_key ? " open" : "")}
            onClick=${(ev) => { if (!ev.target.closest || !ev.target.closest("a,button")) toggle(item.test_key); }}>
          <td><a href=${`#/p/${enc(project)}/tests/${enc(item.test_key)}`}>${item.test_key}</a>
            ${d.titles[item.test_key] ? ` ${d.titles[item.test_key]}` : ""}
            ${item.needs_change ? html`<div class="warn small">⚠ needs change: “${item.needs_change.note}”</div>` : null}</td>
          <td>v${change ? change.from : item.version}${change
            ? html` <span class="warn">→ v${change.to} in ${change.in}</span>` : null}</td>
          ${top ? html`<td><${VerdictText} verdict=${item.first_verdict} /></td>
            <td><${VerdictText} verdict=${item.final_verdict} from=${from} /></td>`
            : html`<td><${VerdictText} verdict=${item.verdict} /></td>`}
          <td><${EvidenceCounts} evidence=${evidenceOf(runs.map((r) => r.id))} /></td>
          <td><${BugChips} project=${project} bugs=${bugsOf(runs.map((r) => r.id))} /></td>
          <td><button type="button" class="btn small" aria-expanded=${open === item.test_key}
              onClick=${() => toggle(item.test_key)}>${open === item.test_key ? "Hide run" : "Open run"}</button></td>
        </tr>
        ${open === item.test_key ? html`<tr class="runrow"><td colspan=${cols}><${RunsOfTest} runs=${runs} /></td></tr>` : null}`)}
      </tbody>
    </table>
    ${!e.items.length ? html`<p class="muted">This execution has no tests.</p>` : null}
  </div>`;
}
