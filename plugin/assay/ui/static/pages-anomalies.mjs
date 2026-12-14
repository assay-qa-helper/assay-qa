// Anomalies: what the explorer found odd while exploring (an error, slowness, a passive security sign, something
// else). One record per cause, with how often it was seen. The pages only show them: dismissing one or filing a bug
// for it is said in Claude Code ("dismiss ACME-N3", "file a bug for ACME-N3"), where the decision is recorded.
import { fileUrl } from "./api.mjs";
import { html, enc, when, useFetch, Loading, copyLine } from "./components.mjs";

const CATEGORY_WORDS = { error: "error", slow: "slow", security: "security", other: "other" };

// "6000 ms (limit 3000 ms)" for a slow one, "status 500" for a request; any other number as name: value.
export function numbersText(a) {
  const n = a.numbers || {};
  const parts = [];
  if (n.duration_ms != null) {
    parts.push(`${n.duration_ms} ms${n.threshold_ms != null ? ` (limit ${n.threshold_ms} ms)` : ""}`);
  }
  if (n.status != null) parts.push(`status ${n.status}`);
  for (const [k, v] of Object.entries(n)) {
    if (!["duration_ms", "threshold_ms", "status"].includes(k)) parts.push(`${k}: ${v}`);
  }
  return parts.join(" · ");
}

function repeatedText(a) {
  if (a.repeated === true) return "happened again on repeat";
  if (a.repeated === false) return "seen once, not repeated";
  return "";
}

function StatusPill({ a }) {
  if (a.status === "open") return html`<span class="pill warn">open</span>`;
  if (a.status === "bug") return html`<span class="pill">bug${a.bug_key ? ` ${a.bug_key}` : ""}</span>`;
  return html`<span class="pill grey">dismissed</span>`;
}

// The anomalies of an area or of an exploration: open ones first, by category, most seen first (the server's order).
export function AnomalyList({ project, anomalies, emptyText = "Nothing odd was recorded here." }) {
  if (!anomalies || !anomalies.length) return html`<p class="muted">${emptyText}</p>`;
  return html`<table class="tbl">
    <thead><tr><th>Anomaly</th><th>Kind</th><th>What</th><th>Seen</th><th>Status</th></tr></thead>
    <tbody>${anomalies.map((a) => html`<tr key=${a.key}>
      <td><a href=${`#/p/${enc(project)}/anomalies/${enc(a.key)}`}>${a.key}</a></td>
      <td>${CATEGORY_WORDS[a.category] || a.category}</td>
      <td>${a.title}
        ${[numbersText(a), repeatedText(a)].filter(Boolean).length
          ? html`<div class="muted small">${[numbersText(a), repeatedText(a)].filter(Boolean).join(" · ")}</div>` : null}
        ${a.seen_before ? html`<div class="muted small">dismissed before (${a.seen_before}): ${a.seen_before_note}</div>` : null}
        ${a.status === "dismissed" && a.decision_note ? html`<div class="muted small">${a.decision_note}</div>` : null}</td>
      <td>${a.seen_count}×</td>
      <td><${StatusPill} a=${a} /></td>
    </tr>`)}</tbody>
  </table>`;
}

// ---- #/p/KEY/anomalies/N ----

export function AnomalyPage({ project, anomalyKey }) {
  const state = useFetch(`/api/anomalies/${enc(anomalyKey)}`);
  const d = state.data;
  if (!d) return html`<${Loading} state=${state} />`;
  if (d.redirect) {
    window.location.hash = `#/p/${enc(d.project)}/anomalies/${enc(d.redirect)}`;
    return null;
  }
  const a = d.anomaly;
  const facts = [a.url, a.area_key, a.role, a.environment].filter(Boolean);
  const say = (line, title) => () => copyLine({ title, line,
    note: "Paste it into Claude Code: the decision is made and recorded there." });
  return html`<div class="detail">
    <div class="muted crumbs">${a.area_key ? html`<a href=${`#/p/${enc(project)}/areas/${enc(a.area_key)}`}>
      ${a.area_key}</a> › ` : null}Anomaly</div>
    <div class="headline"><h1>${a.title}</h1><${StatusPill} a=${a} /></div>
    <div class="row muted">${a.key} · ${CATEGORY_WORDS[a.category] || a.category} · seen ${a.seen_count}× ·
      first ${when(a.created_at)}${a.seen_count > 1 ? ` · last ${when(a.last_seen_at)}` : ""} · recorded by ${a.created_by}</div>
    ${facts.length ? html`<p class="muted">${facts.join(" · ")}</p>` : null}
    ${[numbersText(a), repeatedText(a)].filter(Boolean).length
      ? html`<p><b>${[numbersText(a), repeatedText(a)].filter(Boolean).join(" · ")}</b></p>` : null}
    ${a.detail ? html`<p>${a.detail}</p>` : null}
    ${a.repro ? html`<p><span class="muted">How to reach it:</span> ${a.repro}</p>` : null}
    ${a.seen_before ? html`<p class="muted">Dismissed before as <a href=${`#/p/${enc(project)}/anomalies/${enc(a.seen_before)}`}>
      ${a.seen_before}</a>: ${a.seen_before_note}</p>` : null}
    ${a.status === "dismissed" ? html`<p class="muted">Dismissed by ${a.decided_by}, ${when(a.decided_at)}:
      ${a.decision_note}</p>` : null}
    ${a.status === "bug" && a.bug_key ? html`<p>Bug: <a href=${`#/p/${enc(project)}/bugs/${enc(a.bug_key)}`}>
      ${a.bug_key}</a></p>` : null}
    ${d.evidence.length ? html`<p><span class="muted">Evidence:</span> ${d.evidence.map((ev, i) => html`${i ? " · " : ""}
      <a key=${ev.id} href=${fileUrl(`/api/evidence/${enc(ev.id)}`)} target="_blank" rel="noopener noreferrer">
        ${ev.label}</a>`)}</p>` : html`<p class="muted">No evidence attached.</p>`}
    ${a.status === "open" ? html`<div class="card">
      <p class="muted small">You decide in Claude Code. Say:</p>
      <div class="actions">
        <button type="button" class="btn" onClick=${say(`file a bug for ${a.key}`, `File a bug for ${a.key}`)}>
          file a bug for ${a.key}</button>
        <button type="button" class="btn" onClick=${say(`dismiss ${a.key}`, `Dismiss ${a.key}`)}>
          dismiss ${a.key}</button>
      </div></div>` : null}
  </div>`;
}
