// Areas: a map of the app. Left, the area tree (nesting, test counts, proposed areas marked, "No area", "Show
// retired"); right, the selected area: its management, its exploration safety, and its tests, pages and knowledge.
// Organising tests into areas never changes a test: no new version, no approval, no change to where it may run.
import { useState } from "./vendor/htm-preact-standalone.mjs";
import { get, post, query } from "./api.mjs";
import {
  html, enc, plural, useFetch, useGuard, useAliasRedirect, Loading, notify, confirmDialog, nameDialog, openDialog,
} from "./components.mjs";
import { KNOWLEDGE_TYPES } from "./pages-knowledge.mjs";
import { AnomalyList } from "./pages-anomalies.mjs";
import { TestList, COLUMNS, AreaChips, bulk, treeOrder, pickArea, areaPath } from "./testlist.mjs";

const POLICIES = [
  ["look", "Look only", "fill fields and open dialogs, but never submit a form"],
  ["submit_safe", "Safe submits", "submit forms, but never delete, pay, send, invite or publish"],
  ["all", "Anything", "anything at all (only on environments marked disposable)"],
];
const POLICY_RANK = { look: 0, submit_safe: 1, all: 2 };
const POLICY_PILL = { submit_safe: "safe submits", all: "anything" }; // the default, look only, needs no mark

// Merge an area into another live area that is not below it. Asks, then posts; resolves to the target or null.
// Shared with Approvals (a proposed area: Merge into…). Merging never loosens safety: the target keeps the stricter
// policy and the exclusions of both, and the confirm says what they become.
export async function mergeArea(project, area) {
  const target = await pickArea(project, { title: `Merge ${area.name} into…`, okLabel: "Merge",
                                           excludeBelow: area.key });
  if (!target) return null;
  const [src, dst] = await Promise.all([get(`/api/areas/${enc(area.key)}`), get(`/api/areas/${enc(target.key)}`)]);
  const policies = [src.area.action_policy, dst.area.action_policy];
  const policy = policies.sort((x, y) => POLICY_RANK[x] - POLICY_RANK[y])[0];
  const exclusions = [...new Set([...dst.area.exclusions, ...src.area.exclusions])];
  const label = POLICIES.find((p) => p[0] === policy)[1];
  const ok = await confirmDialog({
    title: `Merge ${area.name} into ${target.name}`, okLabel: "Merge", danger: true,
    message: `Its tests, pages, knowledge and sub-areas move to ${target.name}, and ${area.name} is retired. `
      + `History keeps it. ${target.name} will then explore with ${label}`
      + `${policy !== dst.area.action_policy ? " (the stricter policy)" : ""} and never: `
      + `${exclusions.length ? exclusions.map((x) => `“${x}”`).join(" · ") : "nothing excluded"}.`,
  });
  if (!ok) return null;
  await post(`/api/areas/${enc(area.key)}/merge`, { into: target.key, base_version: area.version });
  notify(`${area.name} merged into ${target.name}`);
  return target;
}

// ---- dialogs ----

// New area: a name, an optional description and a parent. An area the person creates is confirmed at once.
function NewAreaBody({ areas, close }) {
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [parent, setParent] = useState("");
  const submit = (e) => {
    e.preventDefault();
    if (name.trim()) close({ name: name.trim(), description: description.trim(), parent: parent || null });
  };
  return html`<form onSubmit=${submit}>
    <h3>New area</h3>
    <p class="muted small">A part of the app, such as Cart or Checkout. You create it, so it is confirmed at once.</p>
    <label class="field">Name <input aria-label="Name" value=${name} onInput=${(e) => setName(e.target.value)} /></label>
    <label class="field">Description (optional)
      <textarea rows="2" aria-label="Description" value=${description}
                onInput=${(e) => setDescription(e.target.value)}></textarea></label>
    <label class="field">Parent
      <select value=${parent} onChange=${(e) => setParent(e.target.value)}>
        <option value="">Top level</option>
        ${treeOrder(areas).map(({ area }) => html`<option key=${area.key} value=${area.key}>
          ${areaPath(areas, area.key)}</option>`)}
      </select></label>
    <div class="dialog-buttons">
      <button type="button" class="btn" onClick=${() => close(null)}>Cancel</button>
      <button type="submit" class="btn primary" disabled=${!name.trim()}>Create area</button>
    </div>
  </form>`;
}

// Edit exclusions: one per line. Resolves to the list (possibly empty) or null.
function ExclusionsBody({ area, close }) {
  const [text, setText] = useState(area.exclusions.join("\n"));
  const submit = (e) => {
    e.preventDefault();
    close(text.split("\n").map((x) => x.trim()).filter(Boolean));
  };
  return html`<form onSubmit=${submit}>
    <h3>Exclusions in ${area.name}</h3>
    <p class="muted small">One per line: what the explorer must never do or open here, whatever the policy. A
      place starts with "/" (a path on the environment, e.g. "/admin"); anything else is an action, e.g.
      "Delete account".</p>
    <textarea rows="6" aria-label="Exclusions" value=${text} onInput=${(e) => setText(e.target.value)}></textarea>
    <div class="dialog-buttons">
      <button type="button" class="btn" onClick=${() => close(null)}>Cancel</button>
      <button type="submit" class="btn primary">Save exclusions</button>
    </div>
  </form>`;
}

// ---- the tree ----

function Tree({ project, list, selected, overview, showRetired, onShowRetired, folded, onFold, busy, onNew }) {
  const order = treeOrder(list);
  const hasKids = new Set(list.filter((a) => a.parent).map((a) => a.parent));
  // A folded area hides everything below it.
  const hidden = new Set();
  for (const { area } of order) {
    if (area.parent && (folded.has(area.parent) || hidden.has(area.parent))) hidden.add(area.key);
  }
  return html`<aside class="groups area-tree">
    <div class="actions"><button type="button" class="btn primary" disabled=${busy} onClick=${onNew}>New area</button></div>
    ${order.filter(({ area }) => !hidden.has(area.key)).map(({ area: a, depth }) => {
      const kids = hasKids.has(a.key);
      const isFolded = folded.has(a.key);
      // Folded, the count takes in the sub-areas (each test once); unfolded, the sub-areas show their own.
      const n = kids && isFolded ? a.tests_subtree : a.tests;
      return html`<div key=${a.key} class=${"tree-row" + (selected === a.key ? " on" : "")
                                             + (a.status === "retired" ? " retired" : "")}
                       style=${{ paddingLeft: `${depth * 16}px` }}>
        ${kids ? html`<button type="button" class="fold" aria-expanded=${!isFolded}
            aria-label=${(isFolded ? "Unfold " : "Fold ") + a.name} onClick=${() => onFold(a.key)}>
            ${isFolded ? "▸" : "▾"}</button>` : html`<span class="fold"></span>`}
        <a href=${`#/p/${enc(project)}/areas/${enc(a.key)}`} title=${a.key}>${a.name}</a>
        <span class="muted small" title=${kids && isFolded ? "tests here and in its sub-areas" : "tests in this area"}>
          ${n}</span>
        ${a.anomalies_open ? html` <span class="pill warn" title="open anomalies: what the explorer found odd here">⚠ ${
          a.anomalies_open}</span>` : null}
        ${a.status === "proposed" ? html` <span class="pill warn">proposed</span>` : null}
        ${a.status === "retired" ? html` <span class="pill grey">retired${a.merged_into
          ? ` · into ${a.merged_into}` : ""}</span>` : null}
        ${a.status !== "retired" && POLICY_PILL[a.policy] ? html` <span class="pill">${POLICY_PILL[a.policy]}</span>` : null}
      </div>`;
    })}
    ${!list.length ? html`<p class="muted small">No areas yet. Exploring the app proposes them, or create one.</p>` : null}
    <div class=${"tree-row extra" + (selected === "none" ? " on" : "")}>
      <a href=${`#/p/${enc(project)}/areas/none`}>No area · ${plural(overview.no_area, "test")}</a></div>
    ${overview.retired || showRetired ? html`<div class="tree-row extra">
      <button type="button" class="linkish" onClick=${() => onShowRetired(!showRetired)}>
        ${showRetired ? "Hide retired" : `Show retired (${overview.retired})`}</button></div>` : null}
  </aside>`;
}

// ---- the selected area ----

function SuggestionChip({ s, busy, onAccept }) {
  return html`<span class="suggest">
    <span class="pill suggested" title=${`${s.created_by}: “${s.reason}”`}>+ ${s.area_name || s.new_name}? (suggested by
      reviewer)</span>
    <button type="button" class="btn small" disabled=${busy} onClick=${onAccept}>Accept</button></span>`;
}

function Safety({ area, busy, guard }) {
  const retired = area.status === "retired";
  const setPolicy = (e) => {
    const select = e.target;
    const policy = select.value;
    guard(async () => {
      if (policy === area.action_policy) return;
      if (POLICY_RANK[policy] > POLICY_RANK[area.action_policy]) {
        const [, label, what] = POLICIES.find((p) => p[0] === policy);
        const ok = await confirmDialog({ title: `${label} in ${area.name}`, okLabel: "Change policy",
          message: `While exploring ${area.name}, the explorer may then ${what}. Exclusions still apply.` });
        if (!ok) {
          select.value = area.action_policy;
          return;
        }
      }
      try {
        await post(`/api/areas/${enc(area.key)}/policy`, { policy, base_version: area.version });
      } catch (err) {
        select.value = area.action_policy; // the select shows the policy in force, not the one refused
        throw err;
      }
      notify(`Exploration safety in ${area.name}: ${POLICIES.find((p) => p[0] === policy)[1]}`);
    })();
  };
  const editExclusions = guard(async () => {
    const list = await openDialog(ExclusionsBody, { area });
    if (!list) return;
    await post(`/api/areas/${enc(area.key)}/exclusions`, { exclusions: list, base_version: area.version });
    notify(`Exclusions in ${area.name} saved`);
  });
  return html`<div class="card safety">
    <label class="filter"><b>Exploration safety here</b>
      <select aria-label="Exploration safety" value=${area.action_policy} disabled=${busy || retired}
              onChange=${setPolicy}>
        ${POLICIES.map(([v, label]) => html`<option key=${v} value=${v}>${label}</option>`)}
      </select></label>
    <span class="muted small"> (look only · safe submits · anything)</span>
    <div class="muted">Never: ${area.exclusions.length
      ? area.exclusions.map((x, i) => html`${i ? " · " : ""}“${x}”`) : "nothing excluded"}
      <button type="button" class="btn small" disabled=${busy || retired} onClick=${editExclusions}>
        Edit exclusions…</button></div>
  </div>`;
}

function PagesTab({ pages }) {
  if (!pages.length) return html`<p class="muted">No pages explored in this area yet.</p>`;
  return html`<table class="tbl">
    <thead><tr><th>Page</th><th>Title</th><th>Environment</th><th>Role</th><th>Status</th></tr></thead>
    <tbody>${pages.map((p) => html`<tr key=${p.id}>
      <td><code>${p.locator}</code></td><td>${p.title || "—"}</td><td>${p.environment}</td><td>${p.role}</td>
      <td>${p.status.replace("_", " ")}${p.reason ? html` <span class="muted small">${p.reason}</span>` : null}</td>
    </tr>`)}</tbody>
  </table>`;
}

// The area's knowledge (with "Include sub-areas", its sub-areas' too, each naming its area); each item opens on the
// Knowledge page. Items in no area are counted with a link to them, so nothing is out of sight.
function KnowledgeTab({ project, areaKey, knowledge, subs, noArea, nameOf }) {
  const [type, setType] = useState("");
  const inArea = subs ? knowledge : knowledge.filter((k) => k.area_key === areaKey);
  const rows = type ? inArea.filter((k) => k.type === type) : inArea;
  const lead = `${plural(noArea, "knowledge item")} in this project ${noArea === 1 ? "is" : "are"} in no area: `;
  const hint = noArea ? html`<p class="muted small">${lead}<a href=${`#/p/${enc(project)}/knowledge/in/none`}>show
    them</a>.</p>` : null;
  if (!inArea.length) {
    return html`<div><p class="muted">${subs ? "No knowledge here or in its sub-areas yet."
      : "No knowledge in this area yet."}</p>${hint}</div>`;
  }
  const filter = html`<label class="filter">Type <select aria-label="Knowledge type" value=${type}
    onChange=${(e) => setType(e.target.value)}><option value="">All</option>
    ${KNOWLEDGE_TYPES.map((t) => html`<option key=${t} value=${t}>${t.replace(/_/g, " ")}</option>`)}</select></label>`;
  if (!rows.length) {
    return html`<div>${filter}<p class="muted">No knowledge of this type ${subs ? "here or in its sub-areas." : "here."}</p>
      ${hint}</div>`;
  }
  return html`<div>${filter}<table class="tbl">
    <thead><tr><th>Title</th><th>Type</th>${subs ? html`<th>Area</th>` : null}<th>Status</th></tr></thead>
    <tbody>${rows.map((k) => html`<tr key=${k.item_id}>
      <td><a href=${`#/p/${enc(project)}/knowledge/${enc(k.item_id)}`}>${k.title}</a></td>
      <td>${k.type.replace(/_/g, " ")}</td>${subs ? html`<td>${nameOf(k.area_key)}</td>` : null}
      <td class=${k.status === "proposed" ? "warn" : ""}>${k.status} v${k.version}</td>
    </tr>`)}</tbody>
  </table>${hint}</div>`;
}

function AreaDetail({ project, areaKey, list }) {
  const state = useFetch(`/api/areas/${enc(areaKey)}`);
  const [tab, setTab] = useState("tests");
  const [subs, setSubs] = useState(false);
  const [busy, guard] = useGuard();
  const d = state.data;
  const moving = useAliasRedirect(d, "areas");
  if (!d || moving) return html`<${Loading} state=${state} />`;
  const a = d.area;
  const retired = a.status === "retired";
  const nameOf = (key) => (list.find((x) => x.key === key) || { name: key }).name;
  const goTo = (key) => { location.hash = `#/p/${enc(project)}/areas/${enc(key)}`; };

  const rename = guard(async () => {
    const v = await nameDialog({ title: `Rename ${a.key}`, okLabel: "Save", name: a.name, description: a.description });
    if (!v) return;
    await post(`/api/areas/${enc(a.key)}/rename`, { name: v.name, description: v.description,
                                                    base_version: a.version });
    notify(`${a.key} renamed to ${v.name}`);
  });
  const moveUnder = guard(async () => {
    const target = await pickArea(project, { title: `Move ${a.name} under…`, okLabel: "Move", excludeBelow: a.key,
                                             exclude: a.parent_key ? [a.parent_key] : [], top: !!a.parent_key });
    if (!target) return;
    await post(`/api/areas/${enc(a.key)}/move`, { parent: target.key, base_version: a.version });
    notify(`${a.name} moved under ${target.name}`);
  });
  const merge = guard(async () => {
    const target = await mergeArea(project, a);
    if (target) goTo(target.key);
  });
  const retire = guard(async () => {
    const ok = await confirmDialog({ title: `Retire ${a.name}`, okLabel: "Retire area", danger: true,
      message: "It leaves the tree and takes no more changes. Its tests keep it among their areas, and history "
        + "keeps it." });
    if (!ok) return;
    await post(`/api/areas/${enc(a.key)}/retire`, { base_version: a.version });
    notify(`${a.name} retired`);
  });
  const confirmArea = guard(async () => {
    await post(`/api/areas/${enc(a.key)}/confirm`, { base_version: a.version });
    notify(`${a.name} confirmed`);
  });
  const decide = (s, verb) => guard(async () => {
    if (verb === "accept") await post(`/api/area-suggestions/${enc(s.id)}/accept`, {});
    else await post(`/api/area-suggestions/${enc(s.id)}/dismiss`, {});
    notify(verb === "accept" ? `${s.test_key} added to ${s.area_name || s.new_name}`
                             : `Suggestion for ${s.test_key} dismissed`);
  });

  // Suggestions naming this area are for tests not in it yet: listed above the tests. The others (a new area for a
  // test in this one) sit on that test's row.
  const forHere = d.suggestions.filter((s) => s.area === a.key);
  const byTest = new Map();
  for (const s of d.suggestions) {
    if (s.area === a.key) continue;
    if (!byTest.has(s.test_key)) byTest.set(s.test_key, []);
    byTest.get(s.test_key).push(s);
  }
  const areasColumn = { ...COLUMNS.areas, cell: (t) => html`<${AreaChips} areas=${t.areas} />
    ${(byTest.get(t.key) || []).map((s) => html`<${SuggestionChip} key=${s.id} s=${s} busy=${busy}
      onAccept=${decide(s, "accept")} />`)}` };
  const fetchParams = { group: "area", group_key: a.key, ...(subs ? { include_sub_areas: true } : {}) };
  const kids = d.children.map(nameOf);
  const tabs = [["tests", `Tests ${d.tests}`], ["pages", `Pages ${d.pages.length}`],
                ["knowledge", `Knowledge ${subs ? d.knowledge.length
                  : d.knowledge.filter((k) => k.area_key === a.key).length}`],
                ["anomalies", `Anomalies ${(d.anomalies || []).filter((x) => x.status === "open").length}`]];

  return html`<div class="detail">
    <div class="headline area-head">
      <h1>${a.name}</h1>
      <span class="muted">${a.key} · ${a.status}${a.merged_into ? ` into ${a.merged_into}` : ""}</span>
      ${a.parent_key ? html`<span class="muted">under <a href=${`#/p/${enc(project)}/areas/${enc(a.parent_key)}`}>
        ${nameOf(a.parent_key)}</a></span>` : null}
      <span class="spacer"></span>
      ${a.status === "proposed" ? html`<button type="button" class="btn primary" disabled=${busy}
          onClick=${confirmArea}>Confirm</button>` : null}
      <button type="button" class="btn" disabled=${busy || retired} onClick=${rename}>Rename</button>
      <button type="button" class="btn" disabled=${busy || retired} onClick=${moveUnder}>Move under…</button>
      <button type="button" class="btn" disabled=${busy || retired} onClick=${merge}>Merge into…</button>
      <button type="button" class="btn danger" disabled=${busy || retired || kids.length > 0} onClick=${retire}
        title=${kids.length ? "Move or merge its sub-areas first" : null}>Retire</button>
    </div>
    ${a.description ? html`<p class="muted">${a.description}</p>` : null}
    ${retired ? html`<p class="muted">This area is retired: it takes no more changes. Its tests keep it among their
      areas until you move them.</p>` : null}
    ${!retired && kids.length ? html`<p class="muted small">To retire it, move or merge its sub-areas first:
      ${kids.join(", ")}.</p>` : null}
    <${Safety} area=${a} busy=${busy} guard=${guard} />
    <div class="tabbar" role="tablist">
      ${tabs.map(([id, label]) => html`<button type="button" role="tab" key=${id} aria-selected=${tab === id}
          class=${"btn" + (tab === id ? " on" : "")} onClick=${() => setTab(id)}>${label}</button>`)}
    </div>
    ${tab === "tests" ? html`
      ${forHere.length ? html`<div class="card suggestions">
        <b>Suggested for this area</b>
        ${forHere.map((s) => html`<div key=${s.id} class="row">
          <a href=${`#/p/${enc(project)}/tests/${enc(s.test_key)}`}>${s.test_key}</a> ${s.test_title}
          <span class="muted small">${s.created_by}: “${s.reason}”</span>
          <span class="spacer"></span>
          <button type="button" class="btn small" disabled=${busy} onClick=${decide(s, "dismiss")}>Dismiss</button>
          <button type="button" class="btn small primary" disabled=${busy} onClick=${decide(s, "accept")}>Accept</button>
        </div>`)}
      </div>` : null}
      <label class="filter subareas"><input type="checkbox" aria-label="Include sub-areas" checked=${subs}
        onChange=${(e) => setSubs(e.target.checked)} /> Include sub-areas</label>
      <${TestList} project=${project} fetchParams=${fetchParams}
        columns=${[COLUMNS.key, COLUMNS.title, areasColumn, COLUMNS.marks, COLUMNS.last]}
        actions=${[bulk.addArea(a.key), bulk.moveToArea(a.key, a.name), bulk.removeFromArea(a.key, a.name),
                   bulk.addToSet]}
        emptyText=${subs ? "No test here or in its sub-areas matches." : "No test in this area matches."} />` : null}
    ${tab === "pages" ? html`<${PagesTab} pages=${d.pages} />` : null}
    ${tab === "knowledge" ? html`
      ${kids.length ? html`<label class="filter subareas"><input type="checkbox" aria-label="Include sub-areas"
        checked=${subs} onChange=${(e) => setSubs(e.target.checked)} /> Include sub-areas</label>` : null}
      <${KnowledgeTab} project=${project} areaKey=${a.key} knowledge=${d.knowledge}
        subs=${subs} noArea=${d.no_area_knowledge} nameOf=${nameOf} />` : null}
    ${tab === "anomalies" ? html`
      <p class="muted small">What the explorer found odd in this area: errors, slowness, passive security signs and
        other oddities. An anomaly is not a bug until you say so.</p>
      <${AnomalyList} project=${project} anomalies=${d.anomalies} />` : null}
  </div>`;
}

function NoAreaPane({ project }) {
  return html`<div class="detail">
    <div class="headline"><h1>No area</h1></div>
    <p class="muted">Tests in no area. Add them to one to find them on the map.</p>
    <${TestList} project=${project} fetchParams=${{ group: "area", group_key: "none" }}
      columns=${[COLUMNS.key, COLUMNS.title, COLUMNS.marks, COLUMNS.last]}
      actions=${[bulk.addArea(), bulk.addToSet]} emptyText="Every test is in an area." />
  </div>`;
}

// ---- #/p/KEY/areas[/A] ----

export function AreasPage({ project, areaKey }) {
  const [showRetired, setShowRetired] = useState(false);
  const [folded, setFolded] = useState(() => new Set());
  const [busy, guard] = useGuard();
  const state = useFetch(`/api/p/${enc(project)}/areas?${query({ include_retired: showRetired ? "true" : "" })}`);
  const d = state.data;
  if (!d) return html`<${Loading} state=${state} />`;
  const list = d.areas;
  const live = list.filter((a) => a.status !== "retired");
  const first = treeOrder(live)[0];
  const selected = areaKey || (first ? first.area.key : "none");
  const fold = (key) => {
    const next = new Set(folded);
    if (next.has(key)) next.delete(key); else next.add(key);
    setFolded(next);
  };
  const newArea = guard(async () => {
    const v = await openDialog(NewAreaBody, { areas: live });
    if (!v) return;
    const body = { name: v.name, description: v.description, ...(v.parent ? { parent: v.parent } : {}) };
    const r = await post(`/api/p/${enc(project)}/areas`, body);
    notify(`${r.area.name} created`);
    location.hash = `#/p/${enc(project)}/areas/${enc(r.area.key)}`;
  });
  return html`<div class="split">
    <${Tree} project=${project} list=${list} selected=${selected} overview=${d} showRetired=${showRetired}
      onShowRetired=${setShowRetired} folded=${folded} onFold=${fold} busy=${busy} onNew=${newArea} />
    <section class="grow">
      ${selected === "none" ? html`<${NoAreaPane} project=${project} />`
        : html`<${AreaDetail} key=${selected} project=${project} areaKey=${selected} list=${list} />`}
    </section>
  </div>`;
}
