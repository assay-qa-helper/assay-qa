// Sets: the list and one set. A set is only a way to pick tests: no results are shown anywhere for a set.
import { useState } from "./vendor/htm-preact-standalone.mjs";
import { post } from "./api.mjs";
import {
  html, enc, plural, useFetch, useProject, useGuard, useAliasRedirect, Loading, notify, confirmDialog, nameDialog, openDialog,
  copyRunCommand,
} from "./components.mjs";
import { TestList, COLUMNS, bulk, pickCollection, addTestsDialog } from "./testlist.mjs";

// ---- #/p/KEY/sets ----

// The proposals of "Suggest sets from areas", each with a checkbox (all ticked to start). Resolves to the ticked
// area keys or null.
function SuggestBody({ suggestions, close }) {
  const [ticked, setTicked] = useState(() => new Set(suggestions.map((s) => s.area_key)));
  const toggle = (key) => {
    const next = new Set(ticked);
    if (next.has(key)) next.delete(key); else next.add(key);
    setTicked(next);
  };
  const submit = (e) => {
    e.preventDefault();
    if (ticked.size) close(suggestions.map((s) => s.area_key).filter((k) => ticked.has(k)));
  };
  return html`<form onSubmit=${submit}>
    <h3>Suggest sets from areas</h3>
    <p class="muted">One set per area that has tests and no set yet. Tick the ones to create.</p>
    <div class="choices">
      ${suggestions.map((s) => html`<label key=${s.area_key} class="choice">
        <input type="checkbox" checked=${ticked.has(s.area_key)} onChange=${() => toggle(s.area_key)}
               aria-label=${"Create " + s.name} />
        <span><b>${s.name}</b> <span class="muted">${s.area_key} · ${plural(s.test_keys.length, "test")}</span></span>
      </label>`)}
    </div>
    <div class="dialog-buttons">
      <button type="button" class="btn" onClick=${() => close(null)}>Cancel</button>
      <button type="submit" class="btn primary" disabled=${!ticked.size}>
        Create ${plural(ticked.size, "set")}</button>
    </div>
  </form>`;
}

export function SetsPage({ project }) {
  const state = useFetch(`/api/p/${enc(project)}/sets`);
  const sugg = useFetch(`/api/p/${enc(project)}/sets/suggested`);
  const [busy, guard] = useGuard();
  const suggestions = sugg.data ? sugg.data.suggestions : [];

  const newSet = guard(async () => {
    const v = await nameDialog({ title: "New set", okLabel: "Create set" });
    if (!v) return;
    const r = await post(`/api/p/${enc(project)}/sets`, { name: v.name, description: v.description });
    notify(`${r.set.key} ${r.set.name} created`);
    location.hash = `#/p/${enc(project)}/sets/${enc(r.set.key)}`;
  });
  const suggest = guard(async () => {
    const areaKeys = await openDialog(SuggestBody, { suggestions });
    if (!areaKeys) return;
    const r = await post(`/api/p/${enc(project)}/sets/suggested`, { area_keys: areaKeys });
    notify(`${plural(r.sets.length, "set")} created: ${r.sets.map((s) => s.name).join(", ")}`);
  });

  return html`<${Loading} state=${state}>
    <div class="headline"><h1>Sets</h1></div>
    <p class="muted">A set is a way to pick tests to run together. Results live on executions and plans, never on a set.</p>
    <div class="actions">
      <button type="button" class="btn primary" disabled=${busy} onClick=${newSet}>New set</button>
      <button type="button" class="btn" disabled=${busy || !suggestions.length} onClick=${suggest}>
        Suggest sets from areas (${suggestions.length})</button>
    </div>
    ${state.data && state.data.sets.length ? html`<table class="tbl">
      <thead><tr><th>Set</th><th>Tests</th><th>Description</th></tr></thead>
      <tbody>${state.data.sets.map((s) => html`<tr key=${s.key}>
        <td><a href=${`#/p/${enc(project)}/sets/${enc(s.key)}`}><b>${s.key}</b> ${s.name}</a></td>
        <td>${s.test_keys.length}</td>
        <td class=${s.description ? "" : "muted"}>${s.description || "—"}</td>
      </tr>`)}</tbody>
    </table>` : html`<p class="muted">No sets yet. Create one, or let Assay suggest one per area.</p>`}
  <//>`;
}

// ---- #/p/KEY/sets/S ----

export function SetDetailPage({ project, setKey }) {
  const { environments } = useProject();
  const state = useFetch(`/api/sets/${enc(setKey)}`);
  const [busy, guard] = useGuard();
  const d = state.data;
  const moving = useAliasRedirect(d, "sets");
  if (!d || moving) return html`<${Loading} state=${state} />`;
  const s = d.set;

  const rename = guard(async () => {
    const v = await nameDialog({ title: `Rename ${setKey}`, okLabel: "Rename", name: s.name, description: s.description });
    if (!v) return;
    await post(`/api/sets/${enc(setKey)}/rename`, { name: v.name, description: v.description });
    notify(`${setKey} renamed to ${v.name}`);
  });
  const addTests = guard(() => addTestsDialog(project, "set", setKey, s.name));
  // Copies the set's current tests into the plan; later changes to the set do not reach the plan.
  const addToPlan = guard(async () => {
    const plan = await pickCollection(project, "plan");
    if (!plan) return;
    const r = await post(`/api/p/${enc(project)}/bulk`, { action: "add_to_plan", target: plan,
                                                          selection: { filter: { group: "set", group_key: setKey } } });
    notify(`${plural(r.applied, "test")} of ${s.name} copied into ${plan}; tests already in it are kept once`);
  });
  const archive = guard(async () => {
    const ok = await confirmDialog({ title: `Archive ${setKey}`, okLabel: "Archive", danger: true,
      message: `${s.name} leaves the Sets list. Its tests stay, and plans that copied them keep them.` });
    if (!ok) return;
    await post(`/api/sets/${enc(setKey)}/archive`, {});
    notify(`${setKey} archived`);
    location.hash = `#/p/${enc(project)}/sets`;
  });

  return html`<div class="detail">
    <div class="muted crumbs"><a href=${`#/p/${enc(project)}/sets`}>Sets</a> › ${setKey}</div>
    <div class="headline">
      <h1>${s.name}</h1>
      <span class="pill">${plural(s.test_keys.length, "test")}</span>
      ${s.archived ? html`<span class="pill grey">archived</span>` : null}
    </div>
    ${s.description ? html`<p class="muted">${s.description}</p>` : null}
    <div class="actions">
      <button type="button" class="btn" disabled=${busy || s.archived} onClick=${rename}>Rename</button>
      <button type="button" class="btn" disabled=${busy || s.archived} onClick=${addTests}>Add tests…</button>
      <button type="button" class="btn" disabled=${busy || !s.test_keys.length || s.archived} onClick=${addToPlan}>
        Add to plan ▾</button>
      <button type="button" class="btn" disabled=${busy || !s.test_keys.length || s.archived}
        onClick=${guard(() => copyRunCommand(`set ${setKey}`, environments))}>Copy run command</button>
      <button type="button" class="btn danger" disabled=${busy || s.archived} onClick=${archive}>Archive</button>
    </div>
    ${s.archived ? html`<p class="muted">This set is archived.</p>` : null}
    <${TestList} project=${project} fetchParams=${{ group: "set", group_key: setKey }}
      columns=${[COLUMNS.key, COLUMNS.title, COLUMNS.areas, COLUMNS.marks]} filters=${["status", "marks"]}
      actions=${[bulk.removeFromSet(setKey), bulk.copyRunCommand]}
      emptyText=${s.test_keys.length ? "No test of this set matches." : "No tests in this set yet: Add tests…"} />
  </div>`;
}
