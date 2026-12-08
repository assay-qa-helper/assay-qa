// Knowledge: every knowledge item of the project (its latest revision), searchable and filtered by type, status and
// area (including "No area"); and one item: what it says, the exact quotes it rests on, its revisions, the tests that
// cite it, and the user's decisions (confirm, dispute, its area). Each decision records the user and "via: ui".
import { useEffect, useState } from "./vendor/htm-preact-standalone.mjs";
import { post } from "./api.mjs";
import {
  html, enc, when, plural, useFetch, useGuard, Loading, notify, confirmDialog, openDialog,
} from "./components.mjs";
import { pickArea } from "./testlist.mjs";
import { EvidenceBlock, ReferencedBy, useRefs } from "./refs.mjs";

export const KNOWLEDGE_TYPES = ["domain_rule", "flow", "check", "help_doc", "page", "role", "entity", "heuristic",
                                "locator", "test_data", "environment"];
const STATUSES = ["proposed", "confirmed", "disputed"];
const words = (s) => String(s || "").replace(/_/g, " ");

function StatusPill({ k }) {
  const cls = k.status === "proposed" ? " warn" : k.status === "disputed" ? " grey" : "";
  return html`<span class=${"pill" + cls}>${k.status} v${k.version}</span>`;
}

function AreaCell({ project, k }) {
  if (!k.area_key) return html`<span class="muted">no area</span>`;
  return html`<a href=${`#/p/${enc(project)}/areas/${enc(k.area_key)}`}>${k.area_name || k.area_key}</a>`;
}

function useAreas(project) {
  const state = useFetch(`/api/p/${enc(project)}/areas`);
  return state.data ? state.data.areas.filter((a) => a.status !== "retired") : [];
}

function KnowledgeList({ project, area: area0 }) {
  const [q, setQ] = useState("");
  const [typed, setTyped] = useState("");
  const [type, setType] = useState("");
  const [status, setStatus] = useState("");
  const [area, setArea] = useState(area0 || "");
  useEffect(() => {
    const t = setTimeout(() => setQ(typed), 250);
    return () => clearTimeout(t);
  }, [typed]);
  const params = new URLSearchParams();
  if (q.trim()) params.set("q", q.trim());
  if (type) params.set("type", type);
  if (status) params.set("status", status);
  if (area) params.set("area", area);
  const state = useFetch(`/api/p/${enc(project)}/knowledge?${params.toString()}`);
  const areas = useAreas(project);
  const d = state.data;
  const sel = (label, value, set, options) => html`<label class="filter">${label}
    <select aria-label=${label} value=${value} onChange=${(e) => set(e.target.value)}>
      <option value="">All</option>
      ${options.map(([v, l]) => html`<option key=${v} value=${v}>${l}</option>`)}
    </select></label>`;
  return html`<div>
    <div class="headline"><h1>Knowledge</h1>
      ${d ? html`<span class="muted">${[plural(d.counts.total, "item"), `${d.counts.confirmed} confirmed`,
        `${d.counts.proposed} proposed`, `${d.counts.disputed} disputed`, `${d.counts.no_area} in no area`]
        .join(" · ")}</span>` : null}
    </div>
    <div class="filters">
      <input type="search" class="search" aria-label="Search knowledge" placeholder="Search title and text…"
             value=${typed} onInput=${(e) => setTyped(e.target.value)} />
      ${sel("Type", type, setType, KNOWLEDGE_TYPES.map((t) => [t, words(t)]))}
      ${sel("Status", status, setStatus, STATUSES.map((s) => [s, s]))}
      ${sel("Area", area, setArea, [["none", "No area"], ...areas.map((a) => [a.key, a.name])])}
    </div>
    <${Loading} state=${state}>${d ? (d.knowledge.length
      ? html`<table class="tbl">
          <thead><tr><th>Title</th><th>Type</th><th>Area</th><th>Status</th><th>Tests</th><th>Updated</th></tr></thead>
          <tbody>${d.knowledge.map((k) => html`<tr key=${k.item_id}>
            <td><a href=${`#/p/${enc(project)}/knowledge/${enc(k.item_id)}`}>${k.title}</a></td>
            <td>${words(k.type)}</td><td><${AreaCell} project=${project} k=${k} /></td>
            <td><${StatusPill} k=${k} /></td><td>${k.tests || "—"}</td>
            <td class="muted">${when(k.created_at)}</td></tr>`)}</tbody>
        </table>`
      : html`<p class="muted">${d.counts.total ? "No knowledge matches." : "No knowledge in this project yet."}</p>`)
      : null}<//>
  </div>`;
}

function Structured({ value }) {
  const keys = Object.keys(value || {});
  if (!keys.length) return null;
  const show = (v) => (Array.isArray(v)
    ? html`<ul>${v.map((x, i) => html`<li key=${i}>${typeof x === "object" ? JSON.stringify(x) : String(x)}</li>`)}</ul>`
    : typeof v === "object" ? html`<code>${JSON.stringify(v)}</code>` : String(v));
  return html`<div class="card">${keys.map((k) => html`<div class="row" key=${k}><b>${words(k)}</b>
    <div>${show(value[k])}</div></div>`)}</div>`;
}

// The user's own wording. Save confirms it (it is their decision); Save as draft leaves it proposed. Its sources stay.
export function EditKnowledgeBody({ k, close }) {
  const [title, setTitle] = useState(k.title);
  const [body, setBody] = useState(k.body);
  const ok = !!(title.trim() && body.trim());
  const done = (draft) => close({ title: title.trim(), body, draft });
  return html`<form onSubmit=${(e) => { e.preventDefault(); if (ok) done(false); }}>
    <h3>Edit “${k.title}”</h3>
    <label class="field">Title <input aria-label="Title" value=${title} onInput=${(e) => setTitle(e.target.value)} />
    </label>
    <label class="field">Text <textarea aria-label="Text" rows="10" value=${body}
      onInput=${(e) => setBody(e.target.value)}></textarea></label>
    <p class="muted small">Save records it as confirmed by you. Its sources stay: check they still back what it says.</p>
    <div class="dialog-buttons">
      <button type="button" class="btn" onClick=${() => close(null)}>Cancel</button>
      <button type="button" class="btn" disabled=${!ok} onClick=${() => done(true)}>Save as draft</button>
      <button type="submit" class="btn primary" disabled=${!ok}>Save</button>
    </div>
  </form>`;
}

function KnowledgeDetail({ project, itemId }) {
  const state = useFetch(`/api/knowledge/${enc(itemId)}`);
  const refs = useRefs("knowledge", itemId);
  const [busy, guard] = useGuard();
  const d = state.data;
  if (!d) return html`<${Loading} state=${state} />`;
  const k = d.item;
  const decide = (verb) => guard(async () => {
    if (verb === "dispute") {
      const ok = await confirmDialog({ title: `Dispute “${k.title}”`, okLabel: "Dispute", danger: true,
        message: "It stays in the knowledge base marked disputed, not confirmed." });
      if (!ok) return;
    }
    const body = { base_version: k.version };
    if (verb === "confirm") await post(`/api/knowledge/${enc(k.item_id)}/confirm`, body);
    else await post(`/api/knowledge/${enc(k.item_id)}/dispute`, body);
    notify(`“${k.title}” ${verb === "confirm" ? "confirmed" : "disputed"}`);
  });
  const edit = guard(async () => {
    const v = await openDialog(EditKnowledgeBody, { k }, { wide: true });
    if (!v) return;
    await post(`/api/knowledge/${enc(k.item_id)}/edit`, { base_version: k.version, ...v });
    notify(v.draft ? `“${v.title}” saved as proposed` : `“${v.title}” saved and confirmed`);
  });
  const setArea = guard(async () => {
    const a = await pickArea(project, { title: `Area of “${k.title}”`, okLabel: "Save",
                                        exclude: k.area_key ? [k.area_key] : [],
                                        none: k.area_key ? "No area" : null });
    if (!a) return;
    await post(`/api/knowledge/${enc(k.item_id)}/area`, { base_version: k.version, area: a.key });
    notify(a.key ? `“${k.title}” is now in ${a.name}` : `“${k.title}” is now in no area`);
  });
  return html`<div class="detail">
    <div class="muted crumbs"><a href=${`#/p/${enc(project)}/knowledge`}>Knowledge</a> › ${words(k.type)}</div>
    <div class="headline"><h1>${k.title}</h1><span class="pill">${words(k.type)}</span><${StatusPill} k=${k} /></div>
    <div class="row muted">Area: <${AreaCell} project=${project} k=${k} /> · by ${k.author} · ${when(k.created_at)}</div>
    <div class="actions">
      <button type="button" class="btn" disabled=${busy} onClick=${edit}>Edit…</button>
      ${k.status !== "confirmed" ? html`<button type="button" class="btn primary" disabled=${busy}
          onClick=${decide("confirm")}>Confirm</button>` : null}
      ${k.status !== "disputed" ? html`<button type="button" class="btn" disabled=${busy}
          onClick=${decide("dispute")}>Dispute</button>` : null}
      <button type="button" class="btn" disabled=${busy} onClick=${setArea}>
        ${k.area_key ? "Change area…" : "Set area…"}</button>
    </div>
    <div class="card"><p class="body">${k.body}</p></div>
    <${Structured} value=${k.structured} />
    <h3>Sources</h3>
    ${k.citations.length ? k.citations.map((c, i) => html`<div class="card" key=${i}>
        <div class="muted small">${c.source_title || c.source_id}${c.source_kind ? ` · ${words(c.source_kind)}` : ""}</div>
        <p class="body">“${c.quote}”</p></div>`)
      : html`<p class="muted">It cites no source.</p>`}
    <${EvidenceBlock} project=${project} refs=${refs.data && refs.data.from} />
    <${ReferencedBy} project=${project} refs=${refs.data && refs.data.to} />
    <h3>Tests that cite it</h3>
    ${d.tests.length ? html`<table class="tbl">
        <thead><tr><th>Test</th><th>Title</th><th>Status</th><th>Cites</th></tr></thead>
        <tbody>${d.tests.map((t) => html`<tr key=${t.key}>
          <td><a href=${`#/p/${enc(project)}/tests/${enc(t.key)}`}>${t.key}</a></td><td>${t.title}</td>
          <td>${t.status} v${t.version}</td>
          <td class=${t.cites_version < k.version ? "warn" : ""}>v${t.cites_version}${
            t.cites_version < k.version ? " (older)" : ""}</td></tr>`)}</tbody></table>`
      : html`<p class="muted">No test cites it.</p>`}
    <h3>Revisions</h3>
    <table class="tbl">
      <thead><tr><th>Version</th><th>Title</th><th>Status</th><th>By</th><th>When</th><th>Note</th></tr></thead>
      <tbody>${[...d.history].reverse().map((h) => html`<tr key=${h.id}>
        <td>v${h.version}</td><td>${h.title}</td><td>${h.status}</td><td>${h.author}</td>
        <td class="muted">${when(h.created_at)}</td><td class="muted">${h.note || ""}</td></tr>`)}</tbody>
    </table>
  </div>`;
}

export function KnowledgePage({ project, itemId, area }) {
  return itemId ? html`<${KnowledgeDetail} project=${project} itemId=${itemId} />`
    : html`<${KnowledgeList} project=${project} area=${area} />`;
}
