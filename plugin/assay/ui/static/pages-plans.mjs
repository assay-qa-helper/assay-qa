// Plans: the list and one plan. A plan is an ordered list of tests; adding a set copies its tests in at that moment.
// "Where it stands" and the Latest round column come from the plan's standing (final results of its latest round),
// never from a test's own last result.
import { useMemo, useState } from "./vendor/htm-preact-standalone.mjs";
import { post } from "./api.mjs";
import {
  html, enc, when, plural, useFetch, useProject, useGuard, useAliasRedirect, Loading, notify, nameDialog, openDialog, pickDialog,
  copyRunCommand, countLine, verdictClass,
} from "./components.mjs";
import { TestList, COLUMNS, bulk, addTestsDialog } from "./testlist.mjs";

function Links({ links }) {
  if (!links.length) return html`<span class="muted">nothing linked</span>`;
  return links.map((l, i) => html`${i ? " " : ""}<span class="pill" key=${l.key}>${l.kind} ${l.key}</span>`);
}

// ---- #/p/KEY/plans ----

export function PlansPage({ project }) {
  const state = useFetch(`/api/p/${enc(project)}/plans`);
  const [busy, guard] = useGuard();
  const newPlan = guard(async () => {
    const v = await nameDialog({ title: "New plan", okLabel: "Create plan" });
    if (!v) return;
    const r = await post(`/api/p/${enc(project)}/plans`, { name: v.name, description: v.description });
    notify(`${r.plan.key} ${r.plan.name} created`);
    location.hash = `#/p/${enc(project)}/plans/${enc(r.plan.key)}`;
  });
  return html`<${Loading} state=${state}>
    <div class="headline"><h1>Plans</h1></div>
    <p class="muted">A plan is a list of tests for a feature or a release. Adding a set copies its tests in at that moment.</p>
    <div class="actions">
      <button type="button" class="btn primary" disabled=${busy} onClick=${newPlan}>New plan</button>
    </div>
    ${state.data && state.data.plans.length ? html`<table class="tbl">
      <thead><tr><th>Plan</th><th>Tests</th><th>Linked</th><th>Description</th></tr></thead>
      <tbody>${state.data.plans.map((p) => html`<tr key=${p.key}>
        <td><a href=${`#/p/${enc(project)}/plans/${enc(p.key)}`}><b>${p.key}</b> ${p.name}</a></td>
        <td>${p.entries.length}</td>
        <td><${Links} links=${p.links} /></td>
        <td class=${p.description ? "" : "muted"}>${p.description || "—"}</td>
      </tr>`)}</tbody>
    </table>` : html`<p class="muted">No plans yet.</p>`}
  <//>`;
}

// ---- #/p/KEY/plans/P ----

const LINK_KINDS = ["story", "bug", "other"];

function LinkBody({ close }) {
  const [key, setKey] = useState("");
  const [kind, setKind] = useState("story");
  const submit = (e) => {
    e.preventDefault();
    if (key.trim()) close({ key: key.trim(), kind });
  };
  return html`<form onSubmit=${submit}>
    <h3>Link story or bug</h3>
    <label class="field">Tracker key <input aria-label="Tracker key" value=${key} placeholder="ACME-41"
      onInput=${(e) => setKey(e.target.value)} /></label>
    <label class="field">Kind <select aria-label="Kind" value=${kind} onChange=${(e) => setKind(e.target.value)}>
      ${LINK_KINDS.map((k) => html`<option key=${k} value=${k}>${k}</option>`)}</select></label>
    <div class="dialog-buttons">
      <button type="button" class="btn" onClick=${() => close(null)}>Cancel</button>
      <button type="submit" class="btn primary" disabled=${!key.trim()}>Link</button>
    </div>
  </form>`;
}

// The Latest round cell: the test's final result in the plan's latest round that had it. "Not run (added since)"
// when no round had it and it joined the plan after the latest round started (a test skipped in that round, e.g. as
// a draft, is just "not run").
function RoundResult({ standing, project, addedSince }) {
  if (!standing) return html`<span class="muted">—</span>`;
  const link = standing.execution
    ? html` <span class="muted">·</span> <a href=${`#/p/${enc(project)}/executions/${enc(standing.execution)}`}>
        ${standing.execution}</a>` : null;
  if (standing.verdict === "not_run") {
    return html`<span class="muted">○ not run${!standing.execution && addedSince ? " (added since)" : ""}</span>${link}`;
  }
  return html`<span class=${verdictClass(standing.verdict)}>● ${standing.verdict}</span>${link}`;
}

function RoundsTab({ project, history }) {
  if (!history.length) return html`<p class="muted">No rounds yet. Copy the run command and run the plan in Claude Code.</p>`;
  return html`<table class="tbl">
    <thead><tr><th>Round</th><th>Started</th><th>Tests</th><th>First pass</th><th>Final</th><th>Reruns</th></tr></thead>
    <tbody>${history.map((r) => html`<tr key=${r.execution}>
      <td><a href=${`#/p/${enc(project)}/executions/${enc(r.execution)}`}>${r.execution}</a></td>
      <td class="muted">${when(r.created_at)}</td>
      <td>${r.items.length}</td>
      <td>${countLine(r.items.map((i) => i.first_verdict))}</td>
      <td>${countLine(r.items.map((i) => i.final_verdict))}</td>
      <td>${r.reruns.length ? r.reruns.map((k, i) => html`${i ? ", " : ""}<a key=${k}
          href=${`#/p/${enc(project)}/executions/${enc(k)}`}>${k}</a>`) : html`<span class="muted">—</span>`}</td>
    </tr>`)}</tbody>
  </table>`;
}

export function PlanDetailPage({ project, planKey }) {
  const { environments } = useProject();
  const state = useFetch(`/api/plans/${enc(planKey)}`);
  const sets = useFetch(`/api/p/${enc(project)}/sets`);
  const [busy, guard] = useGuard();
  const [tab, setTab] = useState("tests");
  const d = state.data;
  const byKey = useMemo(() => Object.fromEntries(((d && d.standing) || []).map((s) => [s.test_key, s])), [d]);
  const moving = useAliasRedirect(d, "plans");
  if (!d || moving) return html`<${Loading} state=${state} />`;
  const p = d.plan;
  const latestStart = d.history.length ? Date.parse(d.history[0].created_at) : null; // rounds come newest first

  const rename = guard(async () => {
    const v = await nameDialog({ title: `Rename ${planKey}`, okLabel: "Rename", name: p.name, description: p.description });
    if (!v) return;
    await post(`/api/plans/${enc(planKey)}/rename`, { name: v.name, description: v.description });
    notify(`${planKey} renamed to ${v.name}`);
  });
  const addTests = guard(() => addTestsDialog(project, "plan", planKey, p.name));
  // Copies the set's current tests in; later changes to the set do not reach the plan.
  const addSet = guard(async () => {
    const list = (sets.data && sets.data.sets) || [];
    const choice = await pickDialog({
      title: `Add a set's tests to ${p.name}`, okLabel: "Copy tests in", emptyText: "No sets yet.",
      options: list.map((s) => ({ value: s.key, label: s.name, detail: `${s.key} · ${plural(s.test_keys.length, "test")}` })),
    });
    if (!choice || !choice.value) return;
    const r = await post(`/api/p/${enc(project)}/bulk`, { action: "add_to_plan", target: planKey,
                                                          selection: { filter: { group: "set", group_key: choice.value } } });
    notify(`${plural(r.applied, "test")} of ${choice.value} copied into ${planKey}; tests already in it are kept once`);
  });
  const link = guard(async () => {
    const v = await openDialog(LinkBody, {});
    if (!v) return;
    await post(`/api/plans/${enc(planKey)}/link`, v);
    notify(`${v.kind} ${v.key} linked to ${planKey}`);
  });
  const unlink = (key) => guard(async () => {
    await post(`/api/plans/${enc(planKey)}/unlink`, { key });
    notify(`${key} unlinked from ${planKey}`);
  });

  const latestRound = {
    id: "round", label: "Latest round",
    cell: (t) => html`<${RoundResult} standing=${byKey[t.key]} project=${project}
      addedSince=${latestStart !== null && d.added[t.key] && Date.parse(d.added[t.key]) > latestStart} />`,
  };
  return html`<div class="detail">
    <div class="muted crumbs"><a href=${`#/p/${enc(project)}/plans`}>Plans</a> › ${planKey}</div>
    <div class="headline">
      <h1>${p.name}</h1>
      ${p.archived ? html`<span class="pill grey">archived</span>` : null}
    </div>
    ${p.description ? html`<p class="muted">${p.description}</p>` : null}
    <div class="actions">
      <button type="button" class="btn" disabled=${busy} onClick=${addTests}>Add tests…</button>
      <button type="button" class="btn" disabled=${busy} onClick=${addSet}>Add a set's tests ▾</button>
      <button type="button" class="btn" disabled=${busy} onClick=${link}>Link story or bug…</button>
      <button type="button" class="btn" disabled=${busy || !d.tests.length}
        onClick=${guard(() => copyRunCommand(`plan ${planKey}`, environments))}>Copy run command</button>
      <button type="button" class="btn" disabled=${busy} onClick=${rename}>Rename</button>
    </div>
    <div class="line">Linked:
      ${p.links.length ? p.links.map((l) => html`<span class="pill link" key=${l.key}>${l.kind} ${l.key}
          <button type="button" class="x" aria-label=${"Unlink " + l.key} title=${"Unlink " + l.key}
            disabled=${busy} onClick=${unlink(l.key)}>×</button></span> `) : html`<span class="muted">nothing</span>`}
      <span class="muted"> · ${plural(d.tests.length, "test")}</span>
    </div>
    <div class="card standing">
      <b>Where it stands</b> <span class="muted">(final results, latest round)</span>:
      ${d.tests.length ? countLine(d.standing.map((s) => s.verdict)) : html`<span class="muted">no tests yet</span>`}
    </div>
    <div class="tabbar" role="tablist">
      ${[["tests", `Tests ${d.tests.length}`], ["rounds", `Rounds ${d.history.length}`]].map(([id, label]) => html`
        <button type="button" role="tab" key=${id} aria-selected=${tab === id}
          class=${"btn" + (tab === id ? " on" : "")} onClick=${() => setTab(id)}>${label}</button>`)}
    </div>
    ${tab === "tests" ? html`<${TestList} project=${project} fetchParams=${{ group: "plan", group_key: planKey }}
      columns=${[COLUMNS.key, COLUMNS.title, COLUMNS.areas, latestRound]} filters=${["status", "marks"]}
      actions=${[bulk.removeFromPlan(planKey), bulk.copyRunCommand]}
      emptyText=${d.tests.length ? "No test of this plan matches." : "No tests in this plan yet: Add tests… or Add a set's tests."} />`
      : html`<${RoundsTab} project=${project} history=${d.history} />`}
  </div>`;
}
