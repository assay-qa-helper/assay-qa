// The test list used on the Tests page, inside an area, a set and a plan: search, filters, the selection menu,
// bulk actions and pagination. Also the area picker the area writes share. Actions are always <button> elements;
// links only navigate.
import { useEffect, useMemo, useRef, useState } from "./vendor/htm-preact-standalone.mjs";
import { get, post, query } from "./api.mjs";
import {
  html, enc, plural, useFetch, useProject, attempt, notify, confirmDialog, textDialog, pickDialog, copyRunCommand,
  openDialog, Marks, Verdict,
} from "./components.mjs";

export const PAGE_SIZES = [50, 100, 200];

// ---- list controls: selection menu, pagination ----

function SelectionMenu({ pageCount, total, onPage, onAll, onClear, state }) {
  const [open, setOpen] = useState(false);
  const ref = useRef(null);
  useEffect(() => {
    if (!open) return undefined;
    const onDoc = (e) => { if (ref.current && !ref.current.contains(e.target)) setOpen(false); };
    document.addEventListener("click", onDoc);
    return () => document.removeEventListener("click", onDoc);
  }, [open]);
  const pick = (fn) => () => { setOpen(false); fn(); };
  const glyph = state === "all" ? "☑" : state === "some" ? "◩" : "☐";
  return html`<span class="menu-wrap" ref=${ref}>
    <button type="button" class="btn" aria-haspopup="menu" aria-expanded=${open}
            onClick=${() => setOpen(!open)}>${glyph} ▾</button>
    ${open ? html`<div class="menu" role="menu">
      <button type="button" role="menuitem" onClick=${pick(onPage)} disabled=${!pageCount}>
        Select this page (${pageCount})</button>
      <button type="button" role="menuitem" onClick=${pick(onAll)} disabled=${!total}>
        Select all ${total} matching</button>
      <button type="button" role="menuitem" onClick=${pick(onClear)}>Clear selection</button>
    </div>` : null}
  </span>`;
}

export function Pagination({ page, size, total, onPage, onSize }) {
  const pages = Math.max(1, Math.ceil(total / size));
  const first = total ? (page - 1) * size + 1 : 0;
  const last = Math.min(total, page * size);
  return html`<div class="pager">
    <span class="muted">Rows ${first}–${last} of ${total}</span>
    <span class="spacer"></span>
    <label>Page size <select value=${size} onChange=${(e) => onSize(Number(e.target.value))}>
      ${PAGE_SIZES.map((n) => html`<option key=${n} value=${n}>${n}</option>`)}</select></label>
    <button type="button" class="btn" disabled=${page <= 1} onClick=${() => onPage(page - 1)}>‹ Prev</button>
    <span>${page} / ${pages}</span>
    <button type="button" class="btn" disabled=${page >= pages} onClick=${() => onPage(page + 1)}>Next ›</button>
  </div>`;
}

// ---- the test list ----

// Columns a TestList can show. Pass `columns` to pick or relabel, e.g. [COLUMNS.key, COLUMNS.title,
// {...COLUMNS.last, label: "Latest round"}].
export const COLUMNS = {
  key: { id: "key", label: "Key", cell: (t, c) => html`<a href=${`#/p/${enc(c.project)}/tests/${enc(t.key)}`}>${t.key}</a>${
    (t.tool_keys || []).length ? html`<div class="muted small" title=${t.tool_keys.map((k) => k.folder).filter(Boolean).join(", ")
      || "in the test-management tool"}>${t.tool_keys.map((k) => k.tool_key).join(" · ")}</div>` : null}` },
  title: { id: "title", label: "Title", cell: (t) => html`${t.title} <span class="muted small">v${t.version} ${t.status}</span>` },
  status: { id: "status", label: "Status", cell: (t) => `${t.status} v${t.version}` },
  areas: { id: "areas", label: "Areas", cell: (t) => html`<${AreaChips} areas=${t.areas} />` },
  sets: { id: "sets", label: "Sets", cell: (t, c) => names(t.sets, c.setNames) },
  plans: { id: "plans", label: "Plans", cell: (t, c) => names(t.plans, c.planNames) },
  marks: { id: "marks", label: "Marks", cell: (t) => html`<${Marks} marks=${t.marks} />` },
  last: { id: "last", label: "Last result", cell: (t, c) => html`<${Verdict} last=${t.last} project=${c.project} />` },
};
export const DEFAULT_COLUMNS = [COLUMNS.key, COLUMNS.title, COLUMNS.areas, COLUMNS.sets, COLUMNS.marks, COLUMNS.last];

// A test's areas as chips (a retired one greyed). Organising only: a chip says nothing about where a test may run.
export function AreaChips({ areas }) {
  if (!areas || !areas.length) return html`<span class="muted">—</span>`;
  return areas.map((a) => html`<span key=${a.key} class=${"pill" + (a.status === "retired" ? " grey" : "")}
      title=${a.status === "confirmed" ? a.key : `${a.key} · ${a.status}`}>${a.name || a.key}</span> `);
}

function names(keys, map) {
  if (!keys || !keys.length) return html`<span class="muted">—</span>`;
  return keys.map((k) => (map && map[k]) || k).join(", ");
}

const EMPTY_SET = new Set();
export const EMPTY_FILTER = { q: "", status: "", marks: "", last: "" };
export const ALL_FILTERS = ["status", "marks", "last"];

function Filters({ filter, onChange, shown }) {
  const [q, setQ] = useState(filter.q);
  const timer = useRef(null);
  // The debounced search merges into the filter as it is when it fires, so a Status, Marks or Last result
  // change made meanwhile is kept.
  const latest = useRef(filter);
  latest.current = filter;
  useEffect(() => setQ(filter.q), [filter.q]);
  useEffect(() => () => clearTimeout(timer.current), []);
  const onQ = (e) => {
    const v = e.target.value;
    setQ(v);
    clearTimeout(timer.current);
    timer.current = setTimeout(() => onChange({ ...latest.current, q: v }), 250);
  };
  const sel = (name, label, opts) => html`<label class="filter">${label}
    <select value=${filter[name]} onChange=${(e) => onChange({ ...filter, [name]: e.target.value })}>
      <option value="">any</option>
      ${opts.map(([v, l]) => html`<option key=${v} value=${v}>${l}</option>`)}
    </select></label>`;
  return html`<div class="filters">
    <input type="search" class="search" placeholder="Search title, steps and expected results…" value=${q}
           onInput=${onQ} aria-label="Search tests" />
    ${shown.includes("status") ? sel("status", "Status", [["draft", "draft"], ["approved", "approved"],
                                                           ["retired", "retired"]]) : null}
    ${shown.includes("marks") ? sel("marks", "Marks", [["obsolete", "obsolete"], ["needs_change", "needs change"]]) : null}
    ${shown.includes("last") ? sel("last", "Last result", [["pass", "pass"], ["fail", "fail"], ["blocked", "blocked"],
                                                         ["not_run", "not run"]]) : null}
  </div>`;
}

// Every key in a selection: the keys themselves, or each page of the filter.
async function selectionKeys(project, selection) {
  if (selection.keys) return selection.keys;
  const keys = [];
  for (let page = 1; ; page += 1) {
    const d = await get(`/api/p/${enc(project)}/tests?${query({ ...selection.filter, page, size: 200 })}`);
    keys.push(...d.items.map((t) => t.key));
    if (keys.length >= d.total || !d.items.length) return keys;
  }
}

/**
 * TestList({project, fetchParams, actions, columns, filter, onFilterChange, filters, emptyText})
 *  - fetchParams: fixed list parameters, e.g. {group: "set", group_key: "ACME-S1"} or {group: "none"}.
 *  - actions: bulk actions, e.g. [bulk.addToSet, bulk.removeFromSet("ACME-S1"), bulk.copyRunCommand].
 *    Each is {label, run(ctx), primary?, danger?}; ctx = {project, selection, count, keys(), clear(), environments}.
 *    `selection` is what /api/p/P/bulk takes: {keys: [...]} or {filter: {...}} for "all matching".
 *  - filter / onFilterChange: optional, to share the search and filters with the page (the Tests page's group
 *    counts follow them); otherwise the list keeps its own.
 *  - filters: which filter menus to show, default ["status", "marks", "last"]. A hidden filter is not applied.
 *    Inside a set pass ["status", "marks"]: sets show no results anywhere (and leave COLUMNS.last out too).
 */
export function TestList({ project, fetchParams = {}, actions = [], columns = DEFAULT_COLUMNS, filter: outer,
                           onFilterChange, filters = ALL_FILTERS, emptyText = "No tests match." }) {
  const ctxProject = useProject();
  const [inner, setInner] = useState(EMPTY_FILTER);
  const filter = outer || inner;
  const setFilter = onFilterChange || setInner;
  // Empty values are left out: the server reads a missing field as "any" but refuses an empty status.
  const shownFilter = Object.fromEntries(filters.map((k) => [k, filter[k]]));
  const listFilter = Object.fromEntries(Object.entries({ ...fetchParams, q: (filter.q || "").trim(), ...shownFilter })
    .filter(([, v]) => v !== "" && v != null));
  const filterKey = JSON.stringify(listFilter);
  // The page and "all matching" belong to one filter: a new search or group starts on page 1 with no "all".
  const [pageState, setPageState] = useState({ key: filterKey, page: 1 });
  const page = pageState.key === filterKey ? pageState.page : 1;
  const setPage = (p) => setPageState({ key: filterKey, page: p });
  const [size, setSize] = useState(50);
  // Ticked tests belong to the filter (group, search, filters) they were ticked in; paging keeps them.
  const [pickedState, setPickedState] = useState({ key: filterKey, set: new Set() });
  const picked = pickedState.key === filterKey ? pickedState.set : EMPTY_SET;
  const setPicked = (set) => setPickedState({ key: filterKey, set });
  const [allState, setAll] = useState(null); // the filter snapshot when "Select all N matching" is on
  const all = allState && JSON.stringify(allState) === filterKey ? allState : null;
  // "All matching" ends with its filter; it must not come back when the same filter is chosen again.
  useEffect(() => { if (allState && JSON.stringify(allState) !== filterKey) setAll(null); }, [filterKey]);
  const [busy, setBusy] = useState(false);
  const data = useFetch(`/api/p/${enc(project)}/tests?${query({ ...listFilter, page, size })}`);
  const sets = useFetch(`/api/p/${enc(project)}/sets`, columns.some((c) => c.id === "sets"));
  const plans = useFetch(`/api/p/${enc(project)}/plans`, columns.some((c) => c.id === "plans"));
  const setNames = useMemo(() => Object.fromEntries(((sets.data && sets.data.sets) || []).map((s) => [s.key, s.name])),
                           [sets.data]);
  const planNames = useMemo(() => Object.fromEntries(((plans.data && plans.data.plans) || []).map((s) => [s.key, s.name])),
                            [plans.data]);
  const d = data.data;
  const items = d ? d.items : [];
  const total = d ? d.total : 0;
  // After a removal empties the last page, show the new last page.
  useEffect(() => {
    if (d && !d.items.length && page > 1 && d.page === page && d.size === size) {
      setPage(Math.max(1, Math.ceil(d.total / size)));
    }
  }, [d]);
  const count = all ? total : picked.size;
  const clear = () => { setPicked(new Set()); setAll(null); };
  const toggle = (key) => {
    const next = new Set(picked);
    if (next.has(key)) next.delete(key); else next.add(key);
    setPicked(next);
  };
  const selection = all ? { filter: all } : { keys: [...picked] };
  const actx = {
    project, selection, count, clear, environments: ctxProject.environments || [],
    keys: () => selectionKeys(project, selection),
  };
  const run = async (a) => {
    setBusy(true);
    try {
      await attempt(() => a.run(actx));
    } finally {
      setBusy(false);
    }
  };
  const cellCtx = { project, setNames, planNames };
  const state = all ? "all" : picked.size ? "some" : "none";
  return html`<div class="testlist">
    <${Filters} filter=${filter} onChange=${setFilter} shown=${filters} />
    <div class="muted matchline">${d ? (filter.q.trim()
      ? `${plural(total, "test")} match “${filter.q.trim()}” in title, steps or expected results`
      : plural(total, "test")) : " "}${data.loading && d ? " · loading…" : ""}</div>
    <div class="bulkbar">
      <${SelectionMenu} pageCount=${items.length} total=${total} state=${state}
        onPage=${() => { setAll(null); setPicked(new Set([...picked, ...items.map((t) => t.key)])); }}
        onAll=${() => { setPicked(new Set()); setAll(listFilter); }}
        onClear=${clear} />
      <b>${all ? `All ${total} matching selected` : `${count} selected`}</b>
      <span class="spacer"></span>
      ${actions.map((a) => html`<button type="button" key=${a.label}
          class=${"btn" + (a.primary ? " primary" : "") + (a.danger ? " danger" : "")}
          disabled=${!count || busy} onClick=${() => run(a)}>${a.label}</button>`)}
    </div>
    ${data.error && !d ? html`<p class="error">${data.error.message}</p>` : null}
    <table class="tbl">
      <thead><tr><th class="check"></th>${columns.map((c) => html`<th key=${c.id}>${c.label}</th>`)}</tr></thead>
      <tbody>
        ${items.map((t) => html`<tr key=${t.key} class=${t.marks && t.marks.obsolete ? "obsolete" : ""}>
          <td class="check"><input type="checkbox" aria-label=${"Select " + t.key}
              checked=${!!all || picked.has(t.key)} disabled=${!!all} onChange=${() => toggle(t.key)} /></td>
          ${columns.map((c) => html`<td key=${c.id}>${c.cell(t, cellCtx)}</td>`)}
        </tr>`)}
        ${d && !items.length ? html`<tr><td colspan=${columns.length + 1} class="muted">${emptyText}</td></tr>` : null}
      </tbody>
    </table>
    <${Pagination} page=${page} size=${size} total=${total} onPage=${setPage}
      onSize=${(n) => { setSize(n); setPage(1); }} />
  </div>`;
}

// ---- bulk actions (for TestList's `actions`) and the single-test writes they share ----

async function doBulk(ctx, action, extra, done) {
  const r = await post(`/api/p/${enc(ctx.project)}/bulk`, { action, selection: ctx.selection, ...extra });
  notify(done(r.applied));
  ctx.clear();
  return r;
}

// Ask for a set or plan of the project (or a new one, created first). Resolves to its key or null.
export async function pickCollection(project, kind) {
  const isSet = kind === "set";
  const d = isSet ? await get(`/api/p/${enc(project)}/sets`) : await get(`/api/p/${enc(project)}/plans`);
  const list = isSet ? d.sets : d.plans;
  const choice = await pickDialog({
    title: isSet ? "Add to set" : "Add to plan",
    options: list.map((x) => ({ value: x.key, label: x.name,
                                detail: `${x.key} · ${plural(isSet ? x.test_keys.length : x.entries.length, "test")}` })),
    okLabel: "Add",
    newLabel: isSet ? "A new set…" : "A new plan…",
    emptyText: isSet ? "No sets yet: name a new one." : "No plans yet: name a new one.",
  });
  if (!choice) return null;
  if (choice.value) return choice.value;
  const made = isSet ? await post(`/api/p/${enc(project)}/sets`, { name: choice.name })
                     : await post(`/api/p/${enc(project)}/plans`, { name: choice.name });
  return isSet ? made.set.key : made.plan.key;
}

async function addTo(ctx, kind) {
  const target = await pickCollection(ctx.project, kind);
  if (!target) return;
  await doBulk(ctx, kind === "set" ? "add_to_set" : "add_to_plan", { target },
               (n) => `${plural(n, "test")} added to ${target}`);
}

// ---- areas: the tree's order and paths, and the area picker ----

// The areas in tree order (each parent before its sub-areas), each with its depth. An area whose parent is not in
// the list starts a branch of its own.
export function treeOrder(areas) {
  const keys = new Set(areas.map((a) => a.key));
  const kids = new Map();
  for (const a of areas) {
    const parent = a.parent && keys.has(a.parent) ? a.parent : null;
    if (!kids.has(parent)) kids.set(parent, []);
    kids.get(parent).push(a);
  }
  const out = [];
  const seen = new Set();
  const walk = (parent, depth) => {
    for (const a of kids.get(parent) || []) {
      if (seen.has(a.key)) continue; // a loop in the data cannot hang the page
      seen.add(a.key);
      out.push({ area: a, depth });
      walk(a.key, depth + 1);
    }
  };
  walk(null, 0);
  for (const a of areas) if (!seen.has(a.key)) out.push({ area: a, depth: 0 });
  return out;
}

// "Checkout › Payment": an area's name with the names of the areas above it.
export function areaPath(areas, key) {
  const byKey = new Map(areas.map((a) => [a.key, a]));
  const names = [];
  for (let a = byKey.get(key); a && names.length < 50; a = byKey.get(a.parent)) names.unshift(a.name);
  return names.join(" › ");
}

// The area and every area below it.
export function withDescendants(areas, key) {
  const out = new Set([key]);
  for (let grew = true; grew;) {
    grew = false;
    for (const a of areas) if (a.parent && out.has(a.parent) && !out.has(a.key)) { out.add(a.key); grew = true; }
  }
  return out;
}

// Pick a live area of the project (proposed or confirmed; never a retired one). `exclude`: keys not offered;
// `excludeBelow`: an area not offered, nor any area below it (a move or merge target). `top`: also offer "Top level"
// (resolves to {key: null}). Resolves to {key, name} or null.
export async function pickArea(project, { title, okLabel, exclude = [], excludeBelow = null, top = false,
                                          emptyText, none = null } = {}) {
  const d = await get(`/api/p/${enc(project)}/areas`);
  const live = d.areas.filter((a) => a.status !== "retired");
  const skip = new Set([...exclude, ...(excludeBelow ? withDescendants(live, excludeBelow) : [])]);
  const options = treeOrder(live).filter(({ area }) => !skip.has(area.key)).map(({ area }) => ({
    value: area.key, label: areaPath(live, area.key),
    detail: area.status === "proposed" ? `${area.key} · proposed` : area.key }));
  if (top) options.unshift({ value: "__top__", label: "Top level", detail: "no parent" });
  if (none) options.unshift({ value: "__none__", label: none, detail: "" });
  const choice = await pickDialog({ title, okLabel: okLabel || "OK", options,
                                    emptyText: emptyText || "There is no other live area to choose." });
  if (!choice || !choice.value) return null;
  if (choice.value === "__top__") return { key: null, name: "the top level" };
  if (choice.value === "__none__") return { key: null, name: "no area" };
  return { key: choice.value, name: (live.find((a) => a.key === choice.value) || {}).name || choice.value };
}

async function addArea(ctx, except) {
  const a = await pickArea(ctx.project, { title: `Add ${plural(ctx.count, "test")} to an area`, okLabel: "Add",
                                          exclude: except ? [except] : [] });
  if (a) await doBulk(ctx, "add_area", { target: a.key }, (n) => `${plural(n, "test")} added to ${a.name}`);
}

export const bulk = {
  // Organising only: adding, moving or removing an area makes no new version and needs no approval.
  addArea: (except) => ({ label: "Add area…", run: (ctx) => addArea(ctx, except) }),
  moveToArea: (from, fromName) => ({ label: "Move to area…", run: async (ctx) => {
    const a = await pickArea(ctx.project, { title: `Move ${plural(ctx.count, "test")} from ${fromName} to`,
                                            okLabel: "Move", exclude: [from] });
    if (!a) return;
    // Tests not directly in this area (only in a sub-area) are skipped by the server and counted in the notice.
    const r = await post(`/api/p/${enc(ctx.project)}/bulk`, { action: "move_area", selection: ctx.selection,
                                                              target: { from, to: a.key } });
    const skipped = r.skipped || [];
    notify(`${plural(r.applied, "test")} moved from ${fromName} to ${a.name}${skipped.length
      ? `; ${plural(skipped.length, "test")} not directly in ${fromName} left as ${skipped.length === 1 ? "it was" : "they were"}`
      : ""}`);
    ctx.clear();
  } }),
  // Tests only in a sub-area (with "Include sub-areas" on) are skipped by the server and counted in the notice.
  removeFromArea: (key, name) => ({ label: "Remove from this area", run: async (ctx) => {
    const r = await post(`/api/p/${enc(ctx.project)}/bulk`, { action: "remove_area", selection: ctx.selection,
                                                              target: key });
    const skipped = r.skipped || [];
    notify(`${plural(r.applied, "test")} removed from ${name}${skipped.length
      ? `; ${plural(skipped.length, "test")} only in a sub-area left as ${skipped.length === 1 ? "it was" : "they were"}`
      : ""}`);
    ctx.clear();
  } }),
  addToSet: { label: "Add to set ▾", run: (ctx) => addTo(ctx, "set") },
  addToPlan: { label: "Add to plan ▾", run: (ctx) => addTo(ctx, "plan") },
  removeFromSet: (setKey) => ({ label: "Remove from set",
    run: (ctx) => doBulk(ctx, "remove_from_set", { target: setKey }, (n) => `${plural(n, "test")} removed from ${setKey}`) }),
  removeFromPlan: (planKey) => ({ label: "Remove from plan",
    run: (ctx) => doBulk(ctx, "remove_from_plan", { target: planKey }, (n) => `${plural(n, "test")} removed from ${planKey}`) }),
  markObsolete: { label: "Mark obsolete", run: async (ctx) => {
    const ok = await confirmDialog({ title: "Mark obsolete", okLabel: "Mark obsolete",
      message: `${plural(ctx.count, "test")} will stay in history but never run. Restore brings a test back.` });
    if (ok) await doBulk(ctx, "mark_obsolete", {}, (n) => `${plural(n, "test")} marked obsolete`);
  } },
  restore: { label: "Restore", run: (ctx) => doBulk(ctx, "restore", {}, (n) => `${plural(n, "test")} restored`) },
  markNeedsChange: { label: "Mark needs change…", run: async (ctx) => {
    const note = await needsChangeNote(ctx.count);
    if (note) await doBulk(ctx, "mark_needs_change", { note }, (n) => `${plural(n, "test")} marked needs change`);
  } },
  copyRunCommand: { label: "Copy run command", run: async (ctx) => {
    const keys = await ctx.keys();
    if (keys.length) await copyRunCommand(`tests ${keys.join(" ")}`, ctx.environments);
  } },
};

export function needsChangeNote(count) {
  return textDialog({
    title: "Mark needs change",
    label: `What must change? (${plural(count, "test")}; the next agent working on the area drafts a new version)`,
    okLabel: "Mark needs change", placeholder: "new price rules in 3.4", multiline: true,
  });
}

// "Add tests…" inside a set or a plan: a dialog holding a TestList of every test of the project. Ticked tests (or
// all matching) are added to the target; the dialog stays open for more until Close.
function AddTestsBody({ project, kind, target, targetName, close }) {
  const isSet = kind === "set";
  const add = {
    label: `Add to ${targetName || target}`, primary: true,
    run: async (ctx) => {
      const r = await post(`/api/p/${enc(project)}/bulk`, { action: isSet ? "add_to_set" : "add_to_plan", target,
                                                            selection: ctx.selection });
      notify(`${plural(r.applied, "test")} added to ${target}${isSet ? "" : "; tests already in it are kept once"}`);
      ctx.clear();
    },
  };
  return html`<div class="picker">
    <h3>Add tests to ${targetName || target}</h3>
    <p class="muted small">Search or filter, tick tests (or select all matching), then add them.</p>
    <${TestList} project=${project} fetchParams=${{ group: "none" }} actions=${[add]} filters=${["status", "marks"]}
      columns=${[COLUMNS.key, COLUMNS.title, COLUMNS.areas, isSet ? COLUMNS.sets : COLUMNS.plans]} />
    <div class="dialog-buttons"><button type="button" class="btn" onClick=${() => close(null)}>Close</button></div>
  </div>`;
}

export function addTestsDialog(project, kind, target, targetName) {
  return openDialog(AddTestsBody, { project, kind, target, targetName }, { wide: true });
}
