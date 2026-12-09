// References between records, shown the same way everywhere: a chip with the kind's icon, the key or title and the
// status. Its link opens the target in a new tab; its ▸ button expands a preview read from the original row at the
// pinned version. Evidence groups a record's outgoing refs by `rel`; Referenced by lists what points at it.
import { useState } from "./vendor/htm-preact-standalone.mjs";
import { fileUrl } from "./api.mjs";
import { html, enc, useFetch, Loading } from "./components.mjs";

const ICON = { knowledge: "§", test: "✓", run: "▶", artifact: "▤", session: "◷", question: "?", source: "❝",
               bug: "✱", execution: "⚑", area: "◫", evidence: "▣" };

// Where a ref leads: a page of its own, or null when the kind only has a preview (source, question).
export function refHref(project, kind, idOrKey, step) {
  if (!idOrKey) return null;
  const p = `#/p/${enc(project)}`;
  const k = enc(idOrKey);
  switch (kind) {
    case "knowledge": return `${p}/knowledge/${k}`;
    case "test": return `${p}/tests/${k}`;
    case "run": return step ? `#/runs/${k}/step/${step}` : `#/runs/${k}`;
    case "artifact": return `${p}/artifacts/${k}`;
    case "session": return `${p}/sessions/${k}`;
    case "bug": return `${p}/bugs/${k}`;
    case "execution": return `${p}/executions/${k}`;
    case "area": return `${p}/areas/${k}`;
    default: return null;
  }
}

// A refs row seen from one end: the other end as a chip's `r`.
const outgoing = (row) => ({ rel: row.rel, kind: row.to_kind, id: row.to_id, key: row.to_key, title: row.title,
                             status: row.status, version: row.to_version, step: row.to_step });
const incoming = (row) => ({ rel: row.rel, kind: row.from_kind, id: row.from_id, key: row.from_key, title: row.title,
                             status: row.status, version: row.from_version, step: null });

// Every ref of one record: { from: rows leaving it, to: rows pointing at it }.
export function useRefs(kind, id) {
  return useFetch(`/api/refs/${enc(kind)}/${enc(id || "")}`, !!id);
}

function words(s) {
  return String(s || "").replace(/_/g, " ");
}

function Preview({ project, r, hide }) {
  const q = [r.version != null ? `v=${r.version}` : null, r.step != null ? `step=${r.step}` : null]
    .filter(Boolean).join("&");
  const suffix = q ? `?${q}` : "";
  const state = useFetch(`/api/refs/preview/${enc(r.kind)}/${enc(r.id)}${suffix}`);
  return html`<div class="ref-preview"><${Loading} state=${state}>${state.data
    ? html`<${PreviewBody} project=${project} p=${state.data.preview} hide=${hide} />` : null}<//></div>`;
}

function PreviewBody({ project, p, hide }) {
  if (p.kind === "knowledge") {
    return html`<div>
      ${p.newer_exists ? html`<p class="warn small">A newer version exists: v${p.current_version}.</p>` : null}
      <p class="body">${p.body}</p></div>`;
  }
  if (p.kind === "test") {
    return html`<ol class="ref-steps">${p.steps.map((s, i) => html`<li key=${i}
      class=${p.highlight === i + 1 ? "hl" : ""}>${s.action} <span class="muted">→ ${s.expected}</span></li>`)}</ol>`;
  }
  if (p.kind === "run") {
    return html`<div>
      <div class="small muted">${p.test_key}${p.step ? ` · step ${p.step}` : ""} · ${words(p.status)}</div>
      ${p.expected ? html`<p><b>Expected:</b> ${p.expected}</p>` : null}
      ${p.actual ? html`<p><b>Actual:</b> ${p.actual}</p>` : null}
      ${p.screenshot && hide && hide.has(p.screenshot) ? html`<p class="muted small">Screenshot shown above.</p>`
        : p.screenshot ? html`<img class="thumb" alt="screenshot" src=${fileUrl(`/api/evidence/${enc(p.screenshot)}`)} />`
        : null}
      <p><a href=${p.href} target="_blank" rel="noopener">${p.step ? `Open at step ${p.step}` : "Open the run"}</a></p>
    </div>`;
  }
  if (p.kind === "artifact") {
    return html`<div><div class="small muted">${p.key} v${p.version} · ${p.status}</div>
      <p class="body">${p.excerpt}</p></div>`;
  }
  if (p.kind === "evidence" && String(p.status).startsWith("image/")) {
    return html`<div><div class="small muted">${p.title}</div>
      <img class="thumb" alt=${p.title} src=${fileUrl(`/api/evidence/${enc(p.id)}`)} /></div>`;
  }
  return html`<div class="small muted">${words(p.kind)} · ${p.title} · ${words(p.status)}</div>`;
}

// `hide`: ids of evidence already on screen next to the chip; a preview does not show them a second time.
export function RefChip({ project, r, hide }) {
  const [open, setOpen] = useState(false);
  const href = refHref(project, r.kind, r.kind === "knowledge" || r.kind === "run" || r.kind === "question"
    ? r.id : (r.key || r.id), r.step);
  const label = r.key || r.title || r.id;
  const body = html`<span class="ref-icon" aria-hidden="true">${ICON[r.kind] || "•"}</span>
    <span class="ref-label">${label}${r.version != null ? ` v${r.version}` : ""}${r.step != null ? ` · step ${r.step}` : ""}</span>
    ${r.key && r.title ? html`<span class="muted ref-title">${r.title}</span>` : null}
    ${r.status ? html`<span class="pill">${words(r.status)}</span>` : null}`;
  return html`<span class="ref-chip-wrap"><span class="ref-chip">
    <button type="button" class="ref-toggle" aria-expanded=${open} title="Preview"
      onClick=${() => setOpen(!open)}>${open ? "▾" : "▸"}</button>
    ${href ? html`<a href=${href} target="_blank" rel="noopener">${body}</a>` : html`<span>${body}</span>`}
  </span>${open ? html`<${Preview} project=${project} r=${r} hide=${hide} />` : null}</span>`;
}

// `refs`: the rows leaving the record (the `from` list of /api/refs), grouped by rel.
export function EvidenceBlock({ project, refs, hide }) {
  const groups = new Map();
  for (const row of refs || []) {
    if (!groups.has(row.rel)) groups.set(row.rel, []);
    groups.get(row.rel).push(outgoing(row));
  }
  return html`<div class="ref-block"><h3>Evidence</h3>
    ${groups.size ? [...groups].map(([rel, items]) => html`<div class="ref-group" key=${rel}>
        <div class="muted small">${words(rel)}</div>
        ${items.map((r, i) => html`<${RefChip} key=${i} project=${project} r=${r} hide=${hide} />`)}</div>`)
      : html`<p class="muted">Nothing linked as evidence.</p>`}</div>`;
}

// `refs`: the rows pointing at the record (the `to` list of /api/refs).
export function ReferencedBy({ project, refs }) {
  return html`<div class="ref-block"><h3>Referenced by</h3>
    ${(refs || []).length ? refs.map((row, i) => html`<div class="ref-group" key=${i}>
        <${RefChip} project=${project} r=${incoming(row)} /> <span class="muted small">${words(row.rel)}</span></div>`)
      : html`<p class="muted">Nothing refers to it yet.</p>`}</div>`;
}
