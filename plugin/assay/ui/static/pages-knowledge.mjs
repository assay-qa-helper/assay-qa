// Knowledge: every knowledge item of the project (its latest revision), searchable and filtered by type, status and
// area (including "No area"); and one item: what it says, the exact quotes it rests on, its revisions, the tests that
// cite it, and the user's decisions (confirm, dispute, its area). Each decision records the user and "via: ui".
import { useEffect, useState } from "./vendor/htm-preact-standalone.mjs";
import { post } from "./api.mjs";
import {
  html, enc, when, plural, useFetch, useGuard, Loading, notify, confirmDialog, openDialog, PairMarkBadges, markLabel,
} from "./components.mjs";
import { pickArea } from "./testlist.mjs";
import { EvidenceBlock, ReferencedBy, useRefs, refHref } from "./refs.mjs";
import { diffLines } from "./pages-tests.mjs";

export const KNOWLEDGE_TYPES = ["domain_rule", "flow", "check", "help_doc", "page", "role", "entity", "heuristic",
                                "locator", "test_data", "environment"];
const STATUSES = ["proposed", "confirmed", "disputed"];
const words = (s) => String(s || "").replace(/_/g, " ");

function StatusPill({ k }) {
  const cls = k.status === "proposed" ? " warn" : k.status === "disputed" ? " grey" : "";
  return html`<span class=${"pill" + cls}>${k.label || k.status} v${k.version}</span>`;
}

// ---- the one-time note about what "current" means now ----

const NOTE_KEY = "assay.knowledge.current-note-dismissed";
const NOTE_TEXT = "Current now means the latest confirmed revision. Changes proposed to a confirmed rule wait beside it until accepted.";

function noteDismissed() {
  try {
    return localStorage.getItem(NOTE_KEY) === "1";
  } catch (e) {
    return false; // no storage (private window, blocked): the note shows until dismissed in this view
  }
}

export function CurrentMeaningNote() {
  const [hidden, setHidden] = useState(noteDismissed);
  if (hidden) return null;
  const dismiss = () => {
    setHidden(true);
    try {
      localStorage.setItem(NOTE_KEY, "1");
    } catch (e) { /* the note comes back next time; nothing else depends on it */ }
  };
  return html`<div class="card note" role="note"><span>${NOTE_TEXT}</span>
    <button type="button" class="btn" onClick=${dismiss}>Got it</button></div>`;
}

// ---- a proposal waiting beside the current revision ----

function LineDiff({ from, to, label }) {
  const rows = diffLines(String(from || "").split("\n"), String(to || "").split("\n"));
  if (!rows.some((r) => r.op !== "same")) return null;
  return html`<div class="linediff" aria-label=${label}>${rows.map((r, i) => html`<div key=${i} class=${"dl " + r.op}>
    <span class="mark">${r.op === "added" ? "+" : r.op === "removed" ? "−" : " "}</span>${r.step}</div>`)}</div>`;
}

export function ProposalCard({ item, p }) {
  const [note, setNote] = useState("");
  const [reason, setReason] = useState("");
  const [busy, guard] = useGuard();
  const planned = !!p.planned_for;
  const who = p.agent || p.author;
  const heading = planned
    ? `Planned for ${p.planned_for}${p.planned_when ? ` (${p.planned_when})` : ""}`
    : `Proposed change${p.session_key ? ` from ${p.session_key}` : ""} (${who})`;
  const approve = guard(async () => {
    await post(`/api/knowledge/${enc(item.item_id)}/proposals/${p.version}/accept`, { planned: true });
    notify(`“${p.title}” approved as planned for ${p.planned_for}`);
  });
  const accept = guard(async () => {
    await post(`/api/knowledge/${enc(item.item_id)}/proposals/${p.version}/accept`, note.trim() ? { note: note.trim() } : {});
    notify(`“${p.title}” accepted`);
  });
  const activate = guard(async () => {
    await post(`/api/knowledge/${enc(item.item_id)}/proposals/${p.version}/activate`, {});
    notify(`“${p.title}” is now current`);
  });
  const reject = guard(async () => {
    if (!reason.trim()) return;
    await post(`/api/knowledge/${enc(item.item_id)}/proposals/${p.version}/reject`, { reason: reason.trim() });
    notify(`“${p.title}” rejected`);
  });
  return html`<div class="card proposal">
    <div class="headline"><b>${heading}</b> <span class="pill warn">${p.label}</span></div>
    ${planned && p.session_key ? html`<div class="muted small">Written in ${p.session_key} by ${who} · ${when(p.created_at)}</div>` : null}
    ${p.planned_removal ? html`<p class="warn">removes this rule when ${p.planned_for} ships</p>` : null}
    ${p.planned_flag ? html`<div class="muted small">Behind the flag ${p.planned_flag}</div>` : null}
    ${p.stale ? html`<p class="warn">based on v${p.based_on_version}, current is v${item.version}</p>` : null}
    <${LineDiff} label="Title changes" from=${item.title} to=${p.title} />
    <${LineDiff} label="Text changes" from=${item.body} to=${p.body} />
    ${p.changed && p.changed.length ? html`<div class="muted small">Also changes its ${p.changed.join(", ")}</div>` : null}
    ${!p.stale && !planned ? html`<label class="field">Note (optional)
      <input aria-label=${`Note for accepting v${p.version}`} value=${note} onInput=${(e) => setNote(e.target.value)} /></label>` : null}
    <label class="field">Reason for rejecting
      <input aria-label=${`Reason for rejecting v${p.version}`} value=${reason} onInput=${(e) => setReason(e.target.value)} /></label>
    <div class="actions">
      ${p.stale ? null : planned
        ? (p.approved_planned
          ? html`<button type="button" class="btn primary" disabled=${busy} onClick=${activate}>Activate (shipped)</button>`
          : html`<button type="button" class="btn primary" disabled=${busy} onClick=${approve}>Approve as planned</button>`)
        : html`<button type="button" class="btn primary" disabled=${busy} onClick=${accept}>Accept</button>`}
      <button type="button" class="btn" disabled=${busy || !reason.trim()} onClick=${reject}>Reject</button>
    </div>
  </div>`;
}

function Decision({ h }) {
  if (h.decision === "accepted" || h.decision === "rejected") {
    return html`<span>${h.decision} by ${h.decided_by} at ${when(h.decided_at)}${h.decision_note ? `: ${h.decision_note}` : ""}</span>`;
  }
  return h.pending ? html`<span class="muted">waiting for a decision</span>` : null;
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
      <a href=${`#/p/${enc(project)}/knowledge/from-sessions`}>From sessions</a>
    </div>
    <${CurrentMeaningNote} />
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
            <td><a href=${`#/p/${enc(project)}/knowledge/${enc(k.item_id)}`}>${k.title}</a>${k.pending_count
              ? html` <span class="pill warn small">${k.pending_count === 1 ? "1 proposal waiting" : `${k.pending_count} proposals waiting`}</span>`
              : null}${k.open_marks
              ? html` <span class="pill warn small">${k.open_marks === 1 ? "1 open mark" : `${k.open_marks} open marks`}</span>`
              : null}</td>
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
  const origins = { derived_from: (d.origins && d.origins.derived_from) || [], citations: (d.origins && d.origins.citations) || [] };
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
    ${k.retired_at ? html`<div class="card retired-banner"><strong>Retired</strong>${k.retired_into
        ? html` — merged into <a href=${`#/p/${enc(project)}/knowledge/${enc(k.retired_into)}`}>${k.retired_into_title || "another item"}</a>` : null}.
        It takes no new revisions; its history is kept.</div>` : null}
    <div class="headline"><h1>${k.title}</h1><span class="pill">${words(k.type)}</span><${StatusPill} k=${k} /></div>
    <div class="row muted">Area: <${AreaCell} project=${project} k=${k} /> · by ${k.author} · ${when(k.created_at)}</div>
    <${PairMarkBadges} project=${project} kind="knowledge" marks=${k.open_marks} />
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
    ${(d.proposals || []).map((p) => html`<${ProposalCard} key=${p.version} item=${k} p=${p} />`)}
    <h3>Sources</h3>
    ${k.citations.length ? k.citations.map((c, i) => html`<div class="card" key=${i}>
        <div class="muted small">${c.source_title || c.source_id}${c.source_kind ? ` · ${words(c.source_kind)}` : ""}</div>
        <p class="body">“${c.quote}”</p></div>`)
      : html`<p class="muted">It cites no source.</p>`}
    <${EvidenceBlock} project=${project}
      refs=${refs.data && refs.data.from.filter((r) => r.origin !== "citations")} />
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
    <h3>Where did this come from</h3>
    ${origins.derived_from.length || origins.citations.length ? html`<ul>
        ${origins.derived_from.map((r, i) => html`<li key=${"r" + i}>${words(r.rel)}
          <a href=${refHref(project, r.to_kind, r.to_key || r.to_id)}>${r.title || r.to_key || r.to_id}</a></li>`)}
        ${origins.citations.filter((c, i, all) => all.findIndex((o) => o.source_id === c.source_id) === i)
          .map((c, i) => html`<li key=${"c" + i}>quoted from ${c.source_title || c.source_id}</li>`)}</ul>`
      : html`<p class="muted">Nothing recorded: no session or source is linked to it.</p>`}
    <h3>Revisions and decisions</h3>
    <table class="tbl">
      <thead><tr><th>Version</th><th>Label</th><th>Title</th><th>By</th><th>Session</th><th>Agent</th><th>When</th>
        <th>Decision</th><th>Note</th></tr></thead>
      <tbody>${[...d.history].reverse().map((h) => html`<tr key=${h.id}>
        <td>v${h.version}</td><td>${h.label || h.status}</td><td>${h.title}</td><td>${h.author}</td>
        <td class="muted">${h.session_key || ""}</td><td class="muted">${h.agent || ""}</td>
        <td class="muted">${when(h.created_at)}</td><td><${Decision} h=${h} /></td>
        <td class="muted">${h.note || ""}</td></tr>`)}</tbody>
    </table>
  </div>`;
}

// What sessions left waiting for a decision, grouped by session. Planned proposals are decided one at a time on their
// item page; a stale one can only be rejected there.
export function FromSessions({ project }) {
  const state = useFetch(`/api/p/${enc(project)}/knowledge/from-sessions`);
  const [picked, setPicked] = useState({});
  const [busy, guard] = useGuard();
  const d = state.data;
  const keyOf = (p) => `${p.item_id}:${p.version}`;
  const chosen = d ? d.sessions.flatMap((s) => s.proposals).filter((p) => picked[keyOf(p)] && p.batchable && !p.stale) : [];  // a pick that stopped being batchable is not sent
  const toggle = (p) => setPicked({ ...picked, [keyOf(p)]: !picked[keyOf(p)] });
  const confirmSelected = guard(async () => {
    if (!chosen.length) return;  // nothing batchable is picked: do not POST an empty batch
    await post(`/api/p/${enc(project)}/knowledge/confirm-many`,
               { items: chosen.map((p) => ({ item_id: p.item_id, version: p.version })) });
    setPicked({});
    notify(`${plural(chosen.length, "proposal")} confirmed`);
  });
  return html`<div>
    <div class="crumbs muted"><a href=${`#/p/${enc(project)}/knowledge`}>Knowledge</a> › From sessions</div>
    <div class="headline"><h1>From sessions</h1></div>
    <${CurrentMeaningNote} />
    <${Loading} state=${state}>${d ? (d.sessions.length ? html`<div>
      ${d.sessions.map((s) => html`<div class="card" key=${s.key || "no-session"}>
        <div class="headline">${s.key
          ? html`<b>${s.key}</b> <span class="muted">${s.title || s.subject || ""} · ${when(s.updated_at)}</span>`
          : html`<b>No session</b> <span class="muted">written outside a session · ${when(s.updated_at)}</span>`}</div>
        <table class="tbl"><tbody>${s.proposals.map((p) => html`<tr key=${keyOf(p)}>
          <td>${p.batchable && !p.stale
            ? html`<input type="checkbox" aria-label=${`Select ${p.title} v${p.version}`} checked=${!!picked[keyOf(p)]}
                onChange=${() => toggle(p)} />` : null}</td>
          <td><a href=${`#/p/${enc(project)}/knowledge/${enc(p.item_id)}`}>${p.title}</a>
            <span class="muted small"> ${words(p.type)} · v${p.version}${p.pending ? ` (based on v${p.based_on_version})` : ""}</span></td>
          <td><span class="pill warn">${p.label}</span>${p.stale ? html` <span class="warn small">stale: reject it on its page</span>` : null}</td>
          <td class="muted">${p.agent || p.author}</td></tr>`)}</tbody></table>
      </div>`)}
      <div class="actions"><button type="button" class="btn primary" disabled=${busy || !chosen.length}
        onClick=${confirmSelected}>Confirm selected</button></div></div>`
      : html`<p class="muted">No session left a proposal waiting.</p>`) : null}<//>
  </div>`;
}

// ---- a pair mark: the two items side by side ----

function MarkSide({ project, side, letter }) {
  const isTest = side.kind === "test";
  const href = isTest ? `#/p/${enc(project)}/tests/${enc(side.key)}` : `#/p/${enc(project)}/knowledge/${enc(side.id)}`;
  return html`<div class="card mark-side" aria-label=${`Item ${letter}`}>
    <div class="headline"><b>${letter}</b> <a href=${href}>${isTest ? `${side.key} · ` : ""}${side.title}</a>
      <span class="pill">${isTest ? `v${side.version} ${side.status}` : `${words(side.type)} · ${side.label || side.status} v${side.version}`}</span></div>
    ${side.retired_at ? html`<p class="warn">Retired${side.retired_into ? " (merged into another item)" : ""}.</p>` : null}
    ${isTest ? html`<div class="muted small">Areas: ${(side.areas || []).map((a) => a.name || a.key).join(", ") || "none"}</div>
        ${side.preconditions ? html`<p class="body">${side.preconditions}</p>` : null}
        <ol>${side.steps.map((s, i) => html`<li key=${i}>${s.action} → <span class="muted">${s.expected}</span></li>`)}</ol>`
      : html`<div class="muted small">Area: ${side.area_name || side.area_key || "none"}</div>
        <p class="body">${side.body}</p><${Structured} value=${side.structured} />
        <div class="muted small">${side.tests.length
          ? `Cited by ${side.tests.map((t) => `${t.key} (v${t.cites_version})`).join(", ")}` : "No test cites it."}</div>`}
    <div class="actions"><a href=${href}>${isTest ? "Open to revise" : "Open to revise…"}</a></div>
  </div>`;
}

export function MarkPage({ project, markId }) {
  const state = useFetch(`/api/marks/${enc(markId)}`);
  const [note, setNote] = useState("");
  const [busy, guard] = useGuard();
  const d = state.data;
  if (!d) return html`<${Loading} state=${state} />`;
  const m = d.mark;
  const [a, b] = d.items;
  const open = m.status === "open";
  const ok = !!note.trim();
  const dismiss = guard(async () => {
    if (!ok) return;
    await post(`/api/marks/${enc(m.id)}/dismiss`, { note: note.trim() });
    notify("Mark dismissed: not the same");
  });
  const close = guard(async () => {
    if (!ok) return;
    await post(`/api/marks/${enc(m.id)}/close`, { note: note.trim() });
    notify("Mark closed");
  });
  const retire = (from, into, letter) => guard(async () => {
    if (!ok) return;
    await post(`/api/knowledge/${enc(from.id)}/retire`, { into: into.id, note: note.trim() });
    notify(`“${from.title}” retired into “${into.title}”`);
  });
  const canRetire = open && d.kind === "knowledge";
  return html`<div class="detail">
    <div class="muted crumbs"><a href=${`#/p/${enc(project)}/${d.kind === "test" ? "tests" : "knowledge"}`}>${
      d.kind === "test" ? "Tests" : "Knowledge"}</a> › Pair mark</div>
    <div class="headline"><h1>${markLabel(m.label).replace(/^./, (c) => c.toUpperCase())}</h1>
      <span class=${"pill" + (open ? " warn" : " grey")}>${m.status}</span></div>
    <div class="muted">${m.reason || "No reason recorded."}${m.score != null ? ` · score ${m.score}` : ""}${
      m.method ? ` · ${m.method}` : ""} · raised by ${m.origin} · ${when(m.created_at)}</div>
    ${!open && m.decision_note ? html`<p>Decision: ${m.decision_note}</p>` : null}
    <div class="pair">
      <${MarkSide} project=${project} side=${a} letter="A" />
      <${MarkSide} project=${project} side=${b} letter="B" />
    </div>
    ${open ? html`<div class="card">
      <label class="field">Note (needed to decide)
        <input aria-label="Note" value=${note} onInput=${(e) => setNote(e.target.value)} /></label>
      <div class="actions">
        <button type="button" class="btn" disabled=${busy || !ok} onClick=${dismiss}>Dismiss</button>
        <button type="button" class="btn" disabled=${busy || !ok} onClick=${close}>Close</button>
        ${canRetire ? html`<button type="button" class="btn" disabled=${busy || !ok || !!a.retired_at || !!b.retired_at}
          onClick=${retire(a, b, "A")}>Retire A into B</button>
        <button type="button" class="btn" disabled=${busy || !ok || !!a.retired_at || !!b.retired_at}
          onClick=${retire(b, a, "B")}>Retire B into A</button>` : null}
      </div>
      <p class="muted small">Dismiss: they are not the same (the pair is never raised again). Close: dealt with by other
        means, such as a revision. Retiring keeps the item's history and closes its other marks.</p>
    </div>` : null}
  </div>`;
}

export function KnowledgePage({ project, itemId, area, view }) {
  if (view === "sessions") return html`<${FromSessions} project=${project} />`;
  return itemId ? html`<${KnowledgeDetail} project=${project} itemId=${itemId} />`
    : html`<${KnowledgeList} project=${project} area=${area} />`;
}
