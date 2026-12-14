// Executions: the list, one execution (first pass against final, its reruns, per-test results with a summary row per
// run that opens the run page in a new tab). The UI never runs or reruns an execution (it copies the chat line
// instead); it approves the passed drafts of an execution or a trial round that the user ticks.
import { useState } from "./vendor/htm-preact-standalone.mjs";
import { query, post } from "./api.mjs";
import {
  html, enc, when, plural, useFetch, useProject, useGuard, Loading, copyRunCommand, copyLine, countLine, TmLink,
  verdictClass, openDialog, copyText, ExportButton,
} from "./components.mjs";
import { BugChips } from "./pages-bugs.mjs";
import { kindOf, RunSummary, DiffersMarker, words } from "./pages-run.mjs";

function VerdictText({ verdict, from }) {
  const label = !verdict || verdict === "not_run" ? "not run" : words(verdict);
  return html`<span class=${verdictClass(verdict)}>${label}</span>${from ? html` <span class="muted">· ${from}</span>` : null}`;
}

// ---- approve tests from a run source (an execution or a trial round) ----

const RESULT_FILTERS = [["all", "All"], ["passed", "Passed"], ["failed", "Not passed"]];

// The result filter (All · Passed · Not passed), a checkbox per test and "Approve selected". `rows` is
// [{key, passed}] (a run's pass, or runnable for a trial). Filtering to Passed ticks every passed test, to start.
// The server approves only the version that ran, only when it is a draft and still the latest; the rest comes back
// skipped with a reason, and the result stays listed below the bar. The children are called with the selection:
// `show(key)` for the filter and `box(key)` for a row's checkbox.
export function ApproveRuns({ project, source, rows, hint, children }) {
  const [filter, setFilter] = useState("all");
  const [ticked, setTicked] = useState(new Set());
  const [result, setResult] = useState(null);
  const [busy, guard] = useGuard();
  const passed = new Map(rows.map((r) => [r.key, r.passed]));
  const show = (key) => filter === "all" || (filter === "passed") === !!passed.get(key);
  const pick = (f) => {
    setFilter(f);
    setTicked(new Set(f === "passed" ? rows.filter((r) => r.passed).map((r) => r.key) : []));
  };
  const toggle = (key) => {
    const next = new Set(ticked);
    if (next.has(key)) next.delete(key); else next.add(key);
    setTicked(next);
  };
  const keys = rows.map((r) => r.key).filter((k) => ticked.has(k) && show(k));
  const approve = guard(async () => {
    setResult(await post(`/api/p/${enc(project)}/approve-from-runs`, { source, tests: keys }));
    setTicked(new Set());
  });
  const select = {
    show,
    box: (key) => html`<input type="checkbox" aria-label=${"Select " + key} checked=${ticked.has(key)}
      onChange=${() => toggle(key)} />`,
  };
  const render = Array.isArray(children) ? children[0] : children;
  return html`<div>
    <div class="filters" role="group" aria-label="Result filter">
      ${RESULT_FILTERS.map(([id, label]) => html`<button key=${id} type="button" class="btn small"
        aria-pressed=${filter === id} onClick=${() => pick(id)}>${label}</button>`)}
      <button type="button" class="btn primary" disabled=${busy || !keys.length}
        onClick=${approve}>Approve selected${keys.length ? ` (${keys.length})` : ""}</button>
      ${hint ? html`<span class="muted small">${hint}</span>` : null}
    </div>
    ${result ? html`<div class="card" role="status">
      <div><b>Approved ${result.approved.length}</b>${result.approved.length ? html`: ${result.approved.map((a, i) => html`${i ? ", " : ""}<a
        key=${a.test} href=${`#/p/${enc(project)}/tests/${enc(a.test)}`}>${a.test} v${a.version}</a>`)}` : null}</div>
      ${result.skipped.length ? html`<div><b>Skipped ${result.skipped.length}</b>
        <ul>${result.skipped.map((s) => html`<li key=${s.test}>${s.test}: ${s.reason}</li>`)}</ul></div>` : null}
    </div>` : null}
    ${render(select)}
  </div>`;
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
// each has a summary row linking to its run page.
// Whether a draft was looked at before it was tried: by the test reviewer, or not at all because the user said to
// skip the review. Rounds from before reviews were recorded do not know.
const REVIEW_WORDS = { reviewed: "reviewed", skipped: "review skipped", unknown: "review: unknown" };

function TrialRow({ project, r, showTest, select }) {
  const [open, setOpen] = useState(false);
  const verdict = r.verdict || r.status;
  const line = r.summary && r.summary.failure_summary;
  return html`
      <tr class=${r.voided ? "void" : ""}>
        ${select ? html`<td>${r.voided ? null : select.box(r.test_key)}</td>` : null}
        ${showTest ? html`<td><a href=${`#/p/${enc(project)}/tests/${enc(r.test_key)}`}>${r.test_key}</a>${r.review
          && !r.voided ? html`<div class="muted small">${REVIEW_WORDS[r.review]}</div>` : null}</td>
          <td>${r.title}</td>` : null}
        <td>v${r.test_version}${r.approved_version && !r.voided ? html` <span class="pill ok">${r.approved_version
          === r.test_version ? "approved" : `approved as v${r.approved_version}`}</span>` : null}</td><td>${r.voided ? html`<span class="pill grey">void</span> ` : null}<${DiffersMarker} verdict=${verdict} /><${VerdictText} verdict=${verdict} />${r.tries > 1
          ? html` <span class="muted small">· tried ${r.tries}×</span>` : null}<${BugChips} project=${project}
          bugs=${r.bugs} />${line ? html`<div class="bad small">${line}</div>` : null}</td>
        <td>${r.environment}</td><td>${r.evidence || "—"}</td>
        <td class="muted">${r.id ? when(r.finished_at || r.created_at) : "—"}
          ${r.id ? html` <a class="runlink" href=${`#/runs/${enc(r.id)}`} target="_blank" rel="noopener">Open run ↗</a>
          <button type="button" class="btn small" aria-expanded=${open}
            onClick=${() => setOpen(!open)}>${open ? "Hide details" : "Details"}</button>` : null}</td>
      </tr>
      ${r.id && open ? html`<tr class="runrow"><td colspan=${(showTest ? 7 : 5) + (select ? 1 : 0)}>
        <${RunSummary} runId=${r.id} summary=${r.summary} /></td></tr>` : null}`;
}

export function TrialRunList({ project, runs, showTest = true, select = null }) {
  return html`<table class="tbl">
    <thead><tr>${select ? html`<th></th>` : null}${showTest ? html`<th>Test</th><th>Title</th>` : null}<th>Version</th><th>Verdict</th>
      <th>Environment</th><th>Evidence</th><th>When</th></tr></thead>
    <tbody>${runs.filter((r) => !select || select.show(r.test_key)).map((r) => html`<${TrialRow} key=${r.id || r.test_key}
      project=${project} r=${r} showTest=${showTest} select=${select} />`)}</tbody>
  </table>`;
}

const TRIAL_WORDS = [["runnable", "runnable"], ["mismatch", "mismatch"], ["not_runnable", "not runnable"], ["data_issue", "Data issue"],
                     ["unfinished", "unfinished"], ["not_run", "not run yet"]];

export function TrialCounts({ verdicts }) {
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
  const skipped = Object.values(r.reviews || {}).filter((s) => s === "skipped").length;
  return html`<div class="detail">
    <div class="muted crumbs"><a href=${`#/p/${enc(project)}/executions`}>Executions</a> › Trial round</div>
    <div class="headline"><h1>${r.goal || `Trial · ${when(r.started_at)}`}</h1>
      <span class="muted">${roundLabel(r)} · ${r.environment} · ${when(r.started_at)}${r.status === "open" ? " · open"
        : ` – ${when(r.finished_at)}`}</span></div>
    <p><${TrialCounts} verdicts=${r.verdicts} /> <span class="muted">· ${plural(r.tests, "test")}${skipped
      ? ` · review skipped for ${skipped}` : ""}</span></p>
    <p class="muted small">${TRIAL_LEGEND}</p>
    <${ApproveRuns} project=${project} source=${r.id} rows=${d.runs.filter((x) => !x.voided).map((x) => ({
      key: x.test_key, passed: x.verdict === "runnable" }))}>${(select) => html`<${TrialRunList} project=${project}
      runs=${d.runs} select=${select} />`}<//>
  </div>`;
}

// ---- evidence ----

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

// Every run of one test in this execution and its reruns, newest last: one summary row each, linking to its page.
function RunsOfTest({ runs, summaries }) {
  if (!runs.length) return html`<p class="muted">Not run yet.</p>`;
  return html`<div>${runs.map((r) => html`<${RunSummary} key=${r.id} runId=${r.id} label=${r.label}
    summary=${summaries[r.id]} />`)}</div>`;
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
  const cols = top ? 8 : 7;

  return html`<div class="detail">
    <div class="muted crumbs"><a href=${`#/p/${enc(project)}/executions`}>Executions</a> ›
      ${e.parent_key ? html`<a href=${`#/p/${enc(project)}/executions/${enc(e.parent_key)}`}>${e.parent_key}</a> › ` : null}${e.key}</div>
    <div class="headline">
      <h1>${e.title} <span class="muted">· ${e.environment}</span></h1>
      <span class=${"pill" + (e.status === "open" ? " warn" : "")}>${e.status}</span>
    </div>
    ${(d.tm_links || []).length ? html`<div class="muted line">Published to ${d.tm_links.map((l, i) =>
      html`${i ? " · " : ""}<${TmLink} key=${l.tool + l.tool_key} link=${l} />`)}</div>` : null}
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
      <${ExportButton} kind="execution" id=${e.key} />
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
    <${ApproveRuns} project=${project} source=${e.key}
      hint="Executions run approved versions; drafts are approved from trial rounds."
      rows=${e.items.map((i) => ({ key: i.test_key, passed: i.verdict === "pass" }))}>${(select) => html`
    <table class="tbl exec">
      <thead><tr><th></th><th>Test</th><th>Version</th>
        ${top ? html`<th>First (${e.key})</th><th>Final</th>` : html`<th>Result</th>`}
        <th>Evidence</th><th>Bugs</th><th></th></tr></thead>
      <tbody>${rows.filter(({ item }) => select.show(item.test_key)).map(({ item, runs, change, from }) => html`
        <tr key=${item.test_key} class=${"clickable" + (open === item.test_key ? " open" : "")}
            onClick=${(ev) => { if (!ev.target.closest || !ev.target.closest("a,button,input")) toggle(item.test_key); }}>
          <td>${select.box(item.test_key)}</td>
          <td><a href=${`#/p/${enc(project)}/tests/${enc(item.test_key)}`}>${item.test_key}</a>
            ${d.titles[item.test_key] ? ` ${d.titles[item.test_key]}` : ""}
            ${item.needs_change ? html`<div class="warn small">⚠ needs change: “${item.needs_change.note}”</div>` : null}</td>
          <td>v${change ? change.from : item.version}${change
            ? html` <span class="warn">→ v${change.to} in ${change.in}</span>` : null}</td>
          ${top ? html`<td><${DiffersMarker} verdict=${item.first_verdict} /><${VerdictText} verdict=${item.first_verdict} /></td>
            <td><${DiffersMarker} verdict=${item.final_verdict} /><${VerdictText} verdict=${item.final_verdict} from=${from} /></td>`
            : html`<td><${DiffersMarker} verdict=${item.verdict} /><${VerdictText} verdict=${item.verdict} /></td>`}
          <td><${EvidenceCounts} evidence=${evidenceOf(runs.map((r) => r.id))} /></td>
          <td><${BugChips} project=${project} bugs=${bugsOf(runs.map((r) => r.id))} /></td>
          <td>${(() => {
            const live = runs.filter((r) => !((d.run_summaries || {})[r.id] || {}).voided);
            return live.length ? html`<a class="runlink" href=${`#/runs/${enc(live[live.length - 1].id)}`} target="_blank"
              rel="noopener">Open run ↗</a> ` : null;
          })()}<button type="button" class="btn small" aria-expanded=${open === item.test_key}
              onClick=${() => toggle(item.test_key)}>${open === item.test_key ? "Hide details" : "Details"}</button></td>
        </tr>
        ${open === item.test_key ? html`<tr class="runrow"><td colspan=${cols}><${RunsOfTest} runs=${runs} summaries=${d.run_summaries || {}} /></td></tr>` : null}`)}
      </tbody>
    </table>`}<//>
    ${!e.items.length ? html`<p class="muted">This execution has no tests.</p>` : null}
  </div>`;
}
