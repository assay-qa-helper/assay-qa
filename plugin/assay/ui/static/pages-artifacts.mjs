// One artifact: a version select, its status and Approve, where each version was posted, the text, the findings with
// the evidence each cites, and Export .md. The text is rendered by md.mjs: nothing in it is ever run as HTML.
import { useState } from "./vendor/htm-preact-standalone.mjs";
import { post, query } from "./api.mjs";
import {
  html, enc, when, useFetch, useGuard, Loading, notify, confirmDialog, ExportButton,
} from "./components.mjs";
import { EvidenceBlock, ReferencedBy } from "./refs.mjs";
import { Markdown } from "./md.mjs";

const words = (s) => String(s || "").replace(/_/g, " ");

function Posts({ v }) {
  if (!v.posts.length) {
    return html`<p class="muted">${v.data && v.data.posting === "not_recorded" ? "draft (posting not recorded)"
      : "Not posted anywhere."}</p>`;
  }
  return html`<ul class="posts">${v.posts.map((p, i) => html`<li key=${i}>posted to ${p.url
    ? html`<a href=${p.url} target="_blank" rel="noopener">${p.target}</a>` : html`<b>${p.target}</b>`} by ${p.posted_by} on ${when(p.posted_at)}</li>`)}</ul>`;
}

// An import preview (or the record of an import): what each table would get, as a table per category, then the
// conflicts, renumbered keys and rows left out. Read-only; it only shows the summary the import wrote.
function ImportSummary({ v }) {
  const data = v.data || {};
  const tables = data.tables && typeof data.tables === "object" ? Object.entries(data.tables) : [];
  if (!tables.length) return null;
  const actions = [...new Set(tables.flatMap(([, c]) => Object.keys(c)))].sort();
  const list = (title, items, row) => (items && items.length ? html`<section><h2>${title}</h2><ul>${items.map(row)}</ul></section>` : null);
  return html`<section><h2>Rows by table</h2>
    <table class="grid"><thead><tr><th>Table</th>${actions.map((a) => html`<th key=${a}>${words(a)}</th>`)}</tr></thead>
      <tbody>${tables.map(([t, c]) => html`<tr key=${t}><td>${t}</td>
        ${actions.map((a) => html`<td key=${a}>${c[a] || ""}</td>`)}</tr>`)}</tbody></table></section>
    ${list("Conflicts", data.conflicts, (c, i) => html`<li key=${i}>${c.summary} — <b>${c.decision || "needs a decision"}</b></li>`)}
    ${list("Renumbered keys", data.renumbered, (r, i) => html`<li key=${i}>${r.old_key} → ${r.new_key}</li>`)}
    ${list("Not imported", data.omitted, (o, i) => html`<li key=${i}>${o.summary}</li>`)}`;
}

function Findings({ project, v, refs }) {
  const findings = v.data && Array.isArray(v.data.findings) ? v.data.findings : [];
  if (!findings.length) return null;
  return html`<section><h2>Findings</h2>${findings.map((f, i) => {
    const obj = f && typeof f === "object" ? f : { text: String(f) };
    const id = obj.id !== undefined ? obj.id : i;
    const head = ["text", "title", "summary"].map((k) => obj[k]).find(Boolean);
    const rest = Object.entries(obj).filter(([k]) => !["id", "text", "title", "summary", "refs"].includes(k));
    const own = refs.filter((r) => r.note === `finding:${id}`);
    return html`<div class="card" key=${i}>
      <div><b>${String(obj.id !== undefined ? obj.id : i + 1)}</b> ${head ? String(head) : null}</div>
      ${rest.length ? html`<div class="muted small">${rest.map(([k, x]) => `${words(k)}: ${
        typeof x === "string" ? x : JSON.stringify(x)}`).join(" · ")}</div>` : null}
      <${EvidenceBlock} project=${project} refs=${own} /></div>`;
  })}</section>`;
}

export function ArtifactPage({ project, artifactKey }) {
  const [version, setVersion] = useState(null);
  const state = useFetch(`/api/artifacts/${enc(artifactKey)}?${query({ v: version })}`);
  const [busy, guard] = useGuard();
  const d = state.data;
  if (!d) return html`<${Loading} state=${state} />`;
  const a = d.artifact;
  const v = d.version;
  const approve = guard(async () => {
    const ok = await confirmDialog({ title: `Approve ${a.key} v${v.version}`, okLabel: "Approve",
      message: "An earlier approved version is marked superseded." });
    if (!ok) return;
    await post(`/api/artifacts/${enc(a.key)}/approve`, { version: v.version });
    notify(`${a.key} v${v.version} approved`);
  });
  return html`<div class="detail">
    <div class="muted crumbs">${a.session ? html`<a href=${`#/p/${enc(project)}/sessions/${enc(a.session)}`}>${a.session}</a> › `
      : null}${a.key}</div>
    <div class="headline"><h1>${v.title}</h1><span class="pill">${words(a.kind)}</span>
      <span class=${"pill" + (v.status === "draft" ? " warn" : v.status === "superseded" ? " grey" : "")}>${v.status}</span></div>
    <div class="row muted">${a.key} · by ${v.author}, ${when(v.created_at)}</div>
    <div class="actions">
      <label>Version <select aria-label="Version" value=${String(v.version)}
        onChange=${(e) => setVersion(Number(e.target.value))}>
        ${d.history.map((h) => html`<option key=${h.version} value=${String(h.version)}>v${h.version} · ${h.status}</option>`)}
      </select></label>
      ${v.status === "draft" ? html`<button type="button" class="btn primary" disabled=${busy}
        onClick=${approve}>Approve v${v.version}</button>` : null}
      <${ExportButton} kind="artifact" id=${a.key} version=${v.version} />
    </div>
    <${Posts} v=${v} />
    <${Markdown} text=${v.body_md} />
    <${ImportSummary} v=${v} />
    <${Findings} project=${project} v=${v} refs=${d.refs.from} />
    <${ReferencedBy} project=${project} refs=${d.refs.to} />
  </div>`;
}

// One source on a page of its own: the tech analyst's code report (impact analysis or forecast), like an artifact:
// its text and Export .md, with a link back to the story's session.
export function SourcePage({ project, sourceId }) {
  const state = useFetch(`/api/sources/${enc(sourceId)}`);
  const d = state.data;
  if (!d) return html`<${Loading} state=${state} />`;
  const src = d.source;
  const kind = src.origin.split(":")[0];
  return html`<div class="detail">
    <div class="muted crumbs">${d.session ? html`<a href=${`#/p/${enc(project)}/sessions/${enc(d.session)}`}>${d.session}</a> › `
      : null}${src.origin}</div>
    <div class="headline"><h1>${src.title}</h1><span class="pill">${words(kind.replace(/-/g, "_"))}</span></div>
    <div class="row muted">${src.origin} · by ${src.author}, ${when(src.created_at)}</div>
    <div class="actions"><${ExportButton} kind="source" id=${src.id} /></div>
    <${Markdown} text=${src.content} />
  </div>`;
}
