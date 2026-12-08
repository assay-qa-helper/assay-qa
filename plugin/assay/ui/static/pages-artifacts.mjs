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
    <${Findings} project=${project} v=${v} refs=${d.refs.from} />
    <${ReferencedBy} project=${project} refs=${d.refs.to} />
  </div>`;
}
