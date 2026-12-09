// Bugs: drafts written while testing (they wait for the user), bugs filed in the tracker (with a link to the issue)
// and dismissed drafts; each names the tests and runs it came from. Filing in the tracker happens in Claude Code
// ("file bug ACME-B3"), where the tracker write is approved; here the user words a draft, dismisses it, or links the
// issue it became.
import { useState } from "./vendor/htm-preact-standalone.mjs";
import { post } from "./api.mjs";
import {
  html, enc, when, useFetch, useGuard, useAliasRedirect, Loading, notify, confirmDialog, textDialog, openDialog, copyLine,
} from "./components.mjs";

const STATUSES = [["", "Open (draft or filed)"], ["draft", "Drafts"], ["filed", "Filed"], ["dismissed", "Dismissed"]];

// A small chip for a bug: the tracker issue (a link) once filed, else the draft's own key.
export function BugChip({ project, bug }) {
  if (bug.status === "filed" && bug.tracker_key) {
    return bug.tracker_url
      ? html`<a class="pill" href=${bug.tracker_url} target="_blank" rel="noopener noreferrer"
          title="Open in the tracker">${bug.tracker_key} ↗</a>`
      : html`<span class="pill">${bug.tracker_key}</span>`;
  }
  return html`<a class="pill warn" href=${`#/p/${enc(project)}/bugs/${enc(bug.key)}`}
    title="A bug draft: not in the tracker yet">${bug.key} · draft</a>`;
}

export function BugChips({ project, bugs }) {
  return (bugs || []).map((b) => html`<span key=${b.key}> <${BugChip} project=${project} bug=${b} /></span>`);
}

function StatusCell({ project, b }) {
  if (b.status === "filed") return html`<${BugChip} project=${project} bug=${b} />`;
  return html`<span class=${b.status === "draft" ? "warn" : "muted"}>${b.status}</span>`;
}

export function BugTable({ project, bugs }) {
  return html`<table class="tbl">
    <thead><tr><th>Bug</th><th>Summary</th><th>Status</th><th>Tests</th><th>Created</th></tr></thead>
    <tbody>${bugs.map((b) => html`<tr key=${b.key}>
      <td><a href=${`#/p/${enc(project)}/bugs/${enc(b.key)}`}>${b.key}</a></td><td>${b.summary}</td>
      <td><${StatusCell} project=${project} b=${b} /></td>
      <td>${b.test_keys.map((k, i) => html`${i ? ", " : ""}<a href=${`#/p/${enc(project)}/tests/${enc(k)}`}>${k}</a>`)}</td>
      <td class="muted">${when(b.created_at)}</td></tr>`)}</tbody>
  </table>`;
}

function BugsList({ project }) {
  const [status, setStatus] = useState("");
  const state = useFetch(`/api/p/${enc(project)}/bugs?status=${enc(status)}`);
  const d = state.data;
  const shown = d ? (status ? d.bugs : d.bugs.filter((b) => b.status !== "dismissed")) : [];
  return html`<div>
    <div class="headline"><h1>Bugs</h1></div>
    <p class="muted">Bugs found while testing. A draft waits for you; filing it happens in Claude Code, where the
      tracker write is approved.</p>
    <div class="filters"><label class="filter">Show
      <select aria-label="Show" value=${status} onChange=${(e) => setStatus(e.target.value)}>
        ${STATUSES.map(([v, l]) => html`<option key=${v} value=${v}>${l}</option>`)}</select></label></div>
    <${Loading} state=${state}>${d ? (shown.length ? html`<${BugTable} project=${project} bugs=${shown} />`
      : html`<p class="muted">No bugs${status ? ` (${status})` : ""} yet.</p>`) : null}<//>
  </div>`;
}

function EditBugBody({ bug, close }) {
  const [summary, setSummary] = useState(bug.summary);
  const [description, setDescription] = useState(bug.description);
  return html`<form onSubmit=${(e) => { e.preventDefault(); if (summary.trim()) close({ summary: summary.trim(), description }); }}>
    <h3>Edit ${bug.key}</h3>
    <label class="field">Summary <input aria-label="Summary" value=${summary}
      onInput=${(e) => setSummary(e.target.value)} /></label>
    <label class="field">Description <textarea aria-label="Description" rows="12" value=${description}
      onInput=${(e) => setDescription(e.target.value)}></textarea></label>
    <div class="dialog-buttons">
      <button type="button" class="btn" onClick=${() => close(null)}>Cancel</button>
      <button type="submit" class="btn primary" disabled=${!summary.trim()}>Save</button>
    </div>
  </form>`;
}

function BugDetail({ project, bugKey }) {
  const state = useFetch(`/api/bugs/${enc(bugKey)}`);
  const [busy, guard] = useGuard();
  const d = state.data;
  const moving = useAliasRedirect(d, "bugs");
  if (!d || moving) return html`<${Loading} state=${state} />`;
  const b = d.bug;
  const draft = b.status === "draft";
  const edit = guard(async () => {
    const v = await openDialog(EditBugBody, { bug: b }, { wide: true });
    if (!v) return;
    await post(`/api/bugs/${enc(b.key)}/edit`, v);
    notify(`${b.key} saved`);
  });
  const file = () => copyLine({ title: `File ${b.key} in the tracker`, line: `file bug ${b.key}`,
    note: "Paste it into Claude Code: it shows the draft, you approve it there, and the tracker issue is linked here." });
  const link = guard(async () => {
    const key = await textDialog({ title: `Link ${b.key} to a tracker issue`, okLabel: "Link",
                                   label: "The issue it became (filed by hand), e.g. SHOP-123" });
    if (!key) return;
    await post(`/api/bugs/${enc(b.key)}/link`, { tracker_key: key });
    notify(`${b.key} linked to ${key}`);
  });
  const dismiss = guard(async () => {
    const ok = await confirmDialog({ title: `Dismiss ${b.key}`, okLabel: "Dismiss", danger: true,
                                     message: "Not a bug after all: it stays here as dismissed." });
    if (!ok) return;
    await post(`/api/bugs/${enc(b.key)}/dismiss`, {});
    notify(`${b.key} dismissed`);
  });
  return html`<div class="detail">
    <div class="muted crumbs"><a href=${`#/p/${enc(project)}/bugs`}>Bugs</a> › ${b.key}</div>
    <div class="headline"><h1>${b.summary}</h1><${StatusCell} project=${project} b=${b} /></div>
    <div class="row muted">${b.key} · by ${b.created_by} · ${when(b.created_at)}${b.decided_by
      ? ` · ${b.status} by ${b.decided_by} ${when(b.decided_at)}` : ""}${b.note ? ` · ${b.note}` : ""}</div>
    ${draft ? html`<div class="actions">
      <button type="button" class="btn primary" disabled=${busy} onClick=${file}>File in tracker…</button>
      <button type="button" class="btn" disabled=${busy} onClick=${edit}>Edit…</button>
      <button type="button" class="btn" disabled=${busy} onClick=${link}>Link to issue…</button>
      <button type="button" class="btn" disabled=${busy} onClick=${dismiss}>Dismiss</button>
    </div>` : null}
    <div class="card"><p class="body">${b.description || html`<span class="muted">No description.</span>`}</p></div>
    <h3>Found by</h3>
    ${d.tests.length ? html`<ul>${d.tests.map((t) => html`<li key=${t.key}>
      <a href=${`#/p/${enc(project)}/tests/${enc(t.key)}`}>${t.key}</a> ${t.title}</li>`)}</ul>`
      : html`<p class="muted">No test named.</p>`}
    ${d.runs.length ? html`<table class="tbl">
      <thead><tr><th>Run of</th><th>Kind</th><th>Verdict</th><th>Environment</th><th>When</th><th></th></tr></thead>
      <tbody>${d.runs.map((r) => html`<tr key=${r.id}><td>${r.test_key} v${r.test_version}</td><td>${r.kind}</td>
        <td>${(r.verdict || "—").replace(/_/g, " ")}</td><td>${r.environment}</td>
        <td class="muted">${when(r.created_at)}</td>
        <td><a href=${`#/runs/${enc(r.id)}`} target="_blank" rel="noopener">Open run ↗</a></td></tr>`)}</tbody></table>` : null}
  </div>`;
}

export function BugsPage({ project, bugKey }) {
  return bugKey ? html`<${BugDetail} project=${project} bugKey=${bugKey} />` : html`<${BugsList} project=${project} />`;
}
