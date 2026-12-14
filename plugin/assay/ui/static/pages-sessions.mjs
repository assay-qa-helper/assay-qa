// Sessions: the project's sessions with what is waiting on someone, and one session: its timeline, open questions
// (answered here), knowledge proposals (confirm, reject, edit), gates (approve), artifacts, close and cancel.
// Every decision goes through the same service calls as the CLI, as the logged-in user, "via: ui".
import { AnomalyList } from "./pages-anomalies.mjs";
import { useEffect, useState } from "./vendor/htm-preact-standalone.mjs";
import { post, query } from "./api.mjs";
import {
  html, enc, when, plural, useFetch, useGuard, useProject, Loading, notify, confirmDialog, openDialog,
  ExportButton, verdictClass, EvidenceStrip,
} from "./components.mjs";
import { EvidenceBlock } from "./refs.mjs";
import { TrialCounts } from "./pages-executions.mjs";
import { EditKnowledgeBody, KNOWLEDGE_TYPES } from "./pages-knowledge.mjs";

const STATUSES = ["Ongoing", "Waiting", "Running", "Done", "Cancelled"];
const DEFAULT_ON = ["Ongoing", "Waiting", "Running"];
const KINDS = ["story", "pr", "exploration", "bug", "execution", "adhoc"];
const words = (s) => (s === "data_issue" ? "Data issue" : String(s || "").replace(/_/g, " "));

function StatusPill({ status }) {
  const cls = status === "Waiting" ? " warn" : status === "Done" || status === "Cancelled" ? " grey" : "";
  return html`<span class=${"pill" + cls}>${status}</span>`;
}

// "2 questions · 1 proposal": what the session waits for from a person.
function waitingLine(w) {
  const parts = [];
  if (w && w.open_questions) parts.push(plural(w.open_questions, "question"));
  if (w && w.proposed_knowledge) parts.push(plural(w.proposed_knowledge, "proposal"));
  return parts.join(" · ");
}

// "12 min ago": relative times are computed here, the server sends timestamps.
export function ago(iso, nowMs = Date.now()) {
  const min = Math.floor((nowMs - new Date(iso).getTime()) / 60000);
  if (!(min >= 1)) return "just now";
  if (min < 60) return `${min} min ago`;
  if (min < 48 * 60) return `${Math.floor(min / 60)} h ago`;
  return `${Math.floor(min / 1440)} d ago`;
}

// The Now line: what each person (and agent) is doing. An activity signal, not a lock; an old entry reads "last seen".
// "Diana: grooming (challenging the story), 12 min ago · Alex's explorer: exploration, 3 min ago"
export function nowText(n) {
  const who = n.agent ? `${n.who}'s ${n.agent}` : n.who;
  const phase = words(n.phase) + (n.step ? ` (${n.step})` : "");
  if (n.done && !n.stale) return `${who}: finished ${words(n.phase)}, ${ago(n.at)}`;
  return n.stale ? `${who}: last seen ${ago(n.at)} (${words(n.phase)})` : `${who}: ${phase}, ${ago(n.at)}`;
}

function NowLine({ now }) {
  return now && now.length ? html`<div class="row now-line"><b>Now</b> ${now.map(nowText).join(" · ")}</div>` : null;
}

export function SessionsPage({ project }) {
  const me = useProject().user;
  const [on, setOn] = useState(DEFAULT_ON);
  const [kind, setKind] = useState("");
  const [person, setPerson] = useState("");
  const [people, setPeople] = useState([]);
  const q = query({ status: on.join(","), kind, person });
  const state = useFetch(`/api/p/${enc(project)}/sessions?${q}`, on.length > 0);
  const rows = state.data ? state.data.sessions : [];
  useEffect(() => { // everyone seen so far stays pickable, also after the list is narrowed to one person
    const seen = rows.map((r) => r.created_by).filter((n) => n && !people.includes(n));
    if (seen.length) setPeople([...people, ...seen].sort());
  }, [state.data]);
  const toggle = (s) => setOn(on.includes(s) ? on.filter((x) => x !== s) : [...on, s]);
  const names = [...new Set([...(me ? [me] : []), ...people])].sort();
  return html`<div class="detail">
    <div class="headline"><h1>Sessions</h1></div>
    <div class="filters">
      ${STATUSES.map((s) => html`<button type="button" key=${s} class=${"chip" + (on.includes(s) ? " on" : "")}
        aria-pressed=${on.includes(s)} onClick=${() => toggle(s)}>${s}</button>`)}
      <label>Subject <select aria-label="Subject kind" value=${kind} onChange=${(e) => setKind(e.target.value)}>
        <option value="">Any</option>${KINDS.map((k) => html`<option key=${k} value=${k}>${k}</option>`)}</select></label>
      <label>Person <select aria-label="Person" value=${person} onChange=${(e) => setPerson(e.target.value)}>
        <option value="">Anyone</option>${names.map((n) => html`<option key=${n} value=${n}>${n}</option>`)}</select></label>
    </div>
    ${on.length ? html`<${Loading} state=${state}>${rows.length ? html`<table class="rows">
      <thead><tr><th>Session</th><th>Subject</th><th>Title</th><th>Status</th><th>Waiting</th><th>Running</th><th>Now</th>
        <th>Last activity</th></tr></thead>
      <tbody>${rows.map((s) => html`<tr key=${s.key}>
        <td><a href=${`#/p/${enc(project)}/sessions/${enc(s.key)}`}>${s.key}</a></td>
        <td>${s.subject_kind} ${s.subject_ref}</td>
        <td>${s.title || html`<span class="muted">—</span>`}</td>
        <td><${StatusPill} status=${s.display_status} /></td>
        <td>${waitingLine(s.waiting) || html`<span class="muted">nothing</span>`}</td>
        <td>${s.running_agents.length ? s.running_agents.map((a) => `${a.agent} on ${a.item}${a.started_by ? ` (started by ${a.started_by})` : ""}`).join(", ")
          : html`<span class="muted">—</span>`}</td>
        <td>${s.now && s.now.length ? s.now.map(nowText).join(" · ") : html`<span class="muted">—</span>`}</td>
        <td class="muted">${when(s.last_activity)}</td></tr>`)}</tbody></table>`
      : html`<p class="muted">No sessions match.</p>`}<//>`
      : html`<p class="muted">Choose at least one status.</p>`}
  </div>`;
}

// ---- one session ----

function AnswerBody({ q, close }) {
  const [text, setText] = useState("");
  const [record, setRecord] = useState(true);
  const submit = (e) => {
    e.preventDefault();
    if (text.trim()) close({ resolution: text.trim(), record });
  };
  return html`<form onSubmit=${submit}>
    <h3>Answer the question</h3>
    <p>${q.text}</p>
    <label class="field">Answer
      <textarea aria-label="Answer" rows="4" value=${text} onInput=${(e) => setText(e.target.value)}></textarea></label>
    <label class="check"><input type="checkbox" aria-label="Record as an interview answer" checked=${record}
      onChange=${(e) => setRecord(e.target.checked)} /> Record as an interview answer</label>
    <p class="muted small">Recorded, it becomes a source the answer can be traced to; the question is resolved either way.</p>
    <div class="dialog-buttons">
      <button type="button" class="btn" onClick=${() => close(null)}>Cancel</button>
      <button type="submit" class="btn primary" disabled=${!text.trim()}>Save answer</button>
    </div>
  </form>`;
}

function Questions({ project, questions, busy, guard }) {
  const answer = (q) => guard(async () => {
    const v = await openDialog(AnswerBody, { q });
    if (!v) return;
    // the answer is the user's own decision; "record" keeps it as an interview-answer source too
    await post(`/api/questions/${enc(q.id)}/answer`, { resolution: v.resolution, record: v.record });
    notify("Answer saved");
  });
  return html`<section><h2>Questions</h2>
    ${questions.length ? questions.map((q) => { const shown = new Set((q.evidence || []).map((e) => e.id)); return html`<div class="card" key=${q.id}>
      <div class="headline"><b>${q.text}</b> <span class=${"pill" + (q.status === "open" ? " warn" : "")}>${q.status}</span>
        ${q.status === "open" ? html`<button type="button" class="btn primary" disabled=${busy}
          onClick=${answer(q)}>Answer</button>` : null}</div>
      ${q.resolution ? html`<p><b>Answer:</b> ${q.resolution}</p>` : null}
      ${q.evidence && q.evidence.length ? html`<${EvidenceStrip} items=${q.evidence} />` : null}
      <${EvidenceBlock} project=${project} refs=${q.refs.filter((r) => r.from_kind === "question" && !(r.to_kind === "evidence" && shown.has(r.to_id)))} hide=${shown} />
    </div>`; }) : html`<p class="muted">No questions.</p>`}</section>`;
}

function Proposals({ project, proposals, busy, guard }) {
  const decide = (p, verb) => guard(async () => {
    const body = { base_version: p.base_version };
    if (verb === "confirm") await post(`/api/knowledge/${enc(p.item_id)}/confirm`, body);
    else await post(`/api/knowledge/${enc(p.item_id)}/dispute`, body);
    notify(`“${p.title}” ${verb === "confirm" ? "confirmed" : "rejected"}`);
  });
  const edit = (p) => guard(async () => {
    const v = await openDialog(EditKnowledgeBody, { k: { title: p.title, body: p.body } }, { wide: true });
    if (!v) return;
    await post(`/api/knowledge/${enc(p.item_id)}/edit`, { base_version: p.base_version, ...v });
    notify(v.draft ? `“${v.title}” saved as proposed` : `“${v.title}” saved and confirmed`);
  });
  return html`<section><h2>Knowledge proposals</h2>
    ${proposals.length ? proposals.map((p) => html`<div class="card" key=${p.item_id}>
      <div><b>${p.pending ? html`<a href=${`#/p/${enc(project)}/knowledge/${enc(p.item_id)}`}>${p.title}</a>` : p.title}</b> <span class="pill warn">${p.pending ? `proposed change v${p.version}, based on v${p.based_on_version}` : `proposed v${p.version}`}</span></div>
      <p class="body">${p.body}</p>
      ${p.pending ? html`<p class="muted">Waiting for a decision: accept or reject it on <a href=${`#/p/${enc(project)}/knowledge/${enc(p.item_id)}`}>its knowledge page</a>.</p>` : html`<div class="actions">
        <button type="button" class="btn primary" disabled=${busy} onClick=${decide(p, "confirm")}>Confirm</button>
        <button type="button" class="btn" disabled=${busy} onClick=${decide(p, "dispute")}>Reject</button>
        <button type="button" class="btn" disabled=${busy} onClick=${edit(p)}>Edit and confirm</button>
      </div>`}</div>`) : html`<p class="muted">No proposals waiting.</p>`}</section>`;
}

function Gates({ d, sessionKey, busy, guard }) {
  const approve = (gate) => guard(async () => {
    await post(`/api/sessions/${enc(sessionKey)}/gates/${enc(gate)}/approve`, {});
    notify(`${words(gate)} approved`);
  });
  const open = d.session.lifecycle === "open";
  return html`<section><h2>Gates</h2>
    ${d.known_gates.map((g) => {
      const a = d.gates[g];
      return html`<div class="row" key=${g}><b>${words(g)}</b>
        ${a ? html` <span class="pill">approved</span> <span class="muted">by ${a.approver}, ${when(a.created_at)}${a.note
            ? ` — “${a.note}”` : ""}</span>`
          : html` <span class="pill warn">not approved</span>
            ${open ? html` <button type="button" class="btn" disabled=${busy} onClick=${approve(g)}>Approve</button>` : null}`}
      </div>`;
    })}</section>`;
}

function Artifacts({ project, artifacts }) {
  return html`<section><h2>Artifacts</h2>
    ${artifacts.length ? artifacts.map((a) => html`<div class="row" key=${a.key}>
      <a href=${`#/p/${enc(project)}/artifacts/${enc(a.key)}`}>${a.key}</a> <span class="pill">${words(a.kind)}</span>
      ${a.title} <span class="muted">v${a.latest_version} · ${a.status}${a.approved_version ? ` · v${a.approved_version} approved` : ""}</span>
      <${ExportButton} kind="artifact" id=${a.key} /></div>`) : html`<p class="muted">No artifacts yet.</p>`}</section>`;
}

// A story's session lists the pull-request checks that relate to it.
function PrChecks({ project, checks }) {
  return html`<section><h2>PR checks</h2>
    ${checks.length ? checks.map((c) => html`<div class="row" key=${c.session}>
      <a href=${`#/p/${enc(project)}/sessions/${enc(c.session)}`}>${c.session}</a> ${c.title}
      ${c.verdict ? html`<span class="pill">${c.verdict}</span>` : null}
      <span class="muted">${when(c.at)}</span>
      <a href=${`#/p/${enc(project)}/artifacts/${enc(c.artifact)}`}>${c.artifact}</a></div>`)
      : html`<p class="muted">No PR checks yet.</p>`}</section>`;
}

function link(project, e) {
  if (e.kind === "artifact") return `#/p/${enc(project)}/artifacts/${enc(e.key)}`;
  if (e.kind === "execution") return `#/p/${enc(project)}/executions/${enc(e.key)}`;
  return null;
}

function Timeline({ project, items }) {
  return html`<section><h2>Timeline</h2>
    ${items.length ? html`<ul class="timeline">${items.map((e, i) => html`<li key=${i}>
      <span class="muted">${when(e.at)}</span> <span class="pill">${words(e.kind)}</span>
      ${e.kind === "run" ? html`<a href=${`#/runs/${enc(e.id)}`} target="_blank" rel="noopener">${e.label}</a>`
        : link(project, e) ? html`<a href=${link(project, e)}>${e.label}${e.version ? ` v${e.version}` : ""}</a>`
        : `${e.label}${e.version ? ` v${e.version}` : ""}`}</li>`)}</ul>`
      : html`<p class="muted">Nothing has happened yet.</p>`}</section>`;
}

// ---- an exploration session: what the exploration made ----

function ExplorationHeader({ x }) {
  const status = x.status + (x.finished_at ? `, finished ${when(x.finished_at)}` : "");
  return html`<section><h2>Exploration</h2>
    ${x.goal ? html`<p><b>Goal:</b> ${x.goal}</p>` : null}
    <div class="row muted">Environment ${x.environment} · roles ${(x.roles || []).join(", ") || "none"} · budget used
      ${x.entries_used} of ${plural(x.budget_entries, "entry", "entries")}, ${x.budget_minutes} min · ${status}</div>
  </section>`;
}

function TestsCreated({ project, sessionKey, tests }) {
  return html`<section><div class="headline"><h2>Tests created</h2>
      <${ExportButton} kind="tests" id=${sessionKey} label="Export tests .md" disabled=${!tests.length} /></div>
    ${tests.length ? tests.map((t) => html`<div class="row" key=${t.key}>
      <a href=${`#/p/${enc(project)}/tests/${enc(t.key)}`}>${t.key}</a> ${t.title}
      <span class="muted">v${t.version} · ${t.status}</span> <${ExportButton} kind="test" id=${t.key} /></div>`)
      : html`<p class="muted">No tests created yet.</p>`}</section>`;
}

function ExplorationKnowledge({ project, items }) {
  const [type, setType] = useState("");
  const shown = type ? items.filter((k) => k.type === type) : items;
  return html`<section><div class="headline"><h2>Knowledge</h2>
      <label class="filter">Type <select aria-label="Knowledge type" value=${type}
        onChange=${(e) => setType(e.target.value)}><option value="">All</option>
        ${KNOWLEDGE_TYPES.map((t) => html`<option key=${t} value=${t}>${words(t)}</option>`)}</select></label></div>
    ${shown.length ? shown.map((k) => html`<div class="row" key=${k.item_id}>
      <a href=${`#/p/${enc(project)}/knowledge/${enc(k.item_id)}`}>${k.title}</a>
      <span class="pill">${words(k.type)}</span> <span class="muted">${k.status} v${k.version}</span></div>`)
      : html`<p class="muted">${items.length ? "No knowledge of this type." : "No knowledge recorded yet."}</p>`}</section>`;
}

// { runnable: 1, unfinished: 1 } from a round's run verdicts (a run without a verdict is unfinished).
function verdictCounts(verdicts) {
  const n = {};
  for (const v of verdicts) n[v || "unfinished"] = (n[v || "unfinished"] || 0) + 1;
  return n;
}

// The tech analyst's reports on the story (impact analysis and forecast), saved as code sources: listed like
// artifacts, each a link to a page of its own with its text, and Export .md.
function CodeReports({ project, reports }) {
  return html`<section><h2>Code analysis</h2>
    ${reports.length ? reports.map((r) => html`<div class="row" key=${r.id}>
      <a href=${`#/p/${enc(project)}/sources/${enc(r.id)}`}>${r.title}</a>
      <span class="pill">${r.origin.split(":")[0].replace(/-/g, " ")}</span>
      <span class="muted">${r.author} · ${when(r.created_at)}</span>
      <${ExportButton} kind="source" id=${r.id} /></div>`)
      : html`<p class="muted">No code analysis yet.</p>`}</section>`;
}

function TrialRounds({ project, rounds }) {
  return html`<section><h2>Trial rounds</h2>
    ${rounds.length ? rounds.map((r) => html`<div class="row" key=${r.key}>
      <a href=${`#/p/${enc(project)}/executions/trial/${enc(r.key)}`}>${r.key}</a> ${r.goal || ""}
      <span class="muted">${r.environment} · ${plural(r.tests, "test")} · ${r.status}</span>
      ${" "}<${TrialCounts} verdicts=${verdictCounts(r.verdicts)} /></div>`)
      : html`<p class="muted">No trial rounds.</p>`}</section>`;
}

function Runs({ runs }) {
  return html`<section><h2>Runs</h2>
    ${runs.length ? runs.map((r) => html`<div class="row" key=${r.id}>
      <a href=${`#/runs/${enc(r.id)}`} target="_blank" rel="noopener">${r.test_key} v${r.version}</a>
      <span class=${verdictClass(r.verdict)}>${r.verdict ? words(r.verdict) : r.status}</span>
      <span class="muted">${r.environment}${r.round_key ? ` · ${r.round_key}` : ""} · ${when(r.created_at)}</span></div>`)
      : html`<p class="muted">No runs yet.</p>`}</section>`;
}

export function SessionPage({ project, sessionKey }) {
  const state = useFetch(`/api/sessions/${enc(sessionKey)}`);
  const [busy, guard] = useGuard();
  const d = state.data;
  if (!d) return html`<${Loading} state=${state} />`;
  const s = d.session;
  const open = s.lifecycle === "open";
  const end = (verb) => guard(async () => {
    const cancel = verb === "cancel";
    const ok = await confirmDialog({ title: `${cancel ? "Cancel" : "Close"} session ${s.key}`,
      okLabel: cancel ? "Yes, cancel it" : "Yes, close it", danger: cancel,
      message: cancel ? "The session is marked cancelled and leaves the default list. Nothing it produced is deleted."
        : "The session is marked done. Its artifacts, questions and knowledge stay as they are." });
    if (!ok) return;
    if (cancel) await post(`/api/sessions/${enc(s.key)}/cancel`, {});
    else await post(`/api/sessions/${enc(s.key)}/close`, {});
    notify(`Session ${s.key} ${cancel ? "cancelled" : "closed"}`);
  });
  // Whatever was made in this session (a story's session keeps its explorations, tests and knowledge too).
  const made = s.subject_kind === "exploration" || (d.explorations || []).length || (d.tests_created || []).length
    || (d.knowledge || []).length || (d.trial_rounds || []).length || (d.runs || []).length;
  return html`<div class="detail">
    <div class="muted crumbs"><a href=${`#/p/${enc(project)}/sessions`}>Sessions</a> › ${s.key}</div>
    <div class="headline"><h1>${s.title || s.subject_ref}</h1><${StatusPill} status=${s.display_status} /></div>
    <div class="row muted">${s.key} · ${s.subject_kind} ${s.subject_ref} · started by ${s.created_by}, ${when(s.created_at)}
      ${s.running_agents.length ? ` · running: ${s.running_agents.map((a) => `${a.agent} on ${a.item}${a.started_by ? ` (started by ${a.started_by})` : ""}`).join(", ")}` : ""}</div>
    <${NowLine} now=${d.now} />
    <div class="actions">
      <${ExportButton} kind="session" id=${s.key} label="Export session .md" />
      <${ExportButton} kind="questions" id=${s.key} label="Export questions .md" />
      ${open ? html`<button type="button" class="btn" disabled=${busy} onClick=${end("close")}>Close session</button>
        <button type="button" class="btn" disabled=${busy} onClick=${end("cancel")}>Cancel session</button>` : null}
    </div>
    ${made ? html`${(d.explorations || []).map((x) => html`<${ExplorationHeader} key=${x.id} x=${x} />`)}
      <${TestsCreated} project=${project} sessionKey=${s.key} tests=${d.tests_created} />
      <${ExplorationKnowledge} project=${project} items=${d.knowledge} />
      ${(d.anomalies || []).length ? html`<section><h2>Anomalies</h2>
        <${AnomalyList} project=${project} anomalies=${d.anomalies} /></section>` : null}` : null}
    ${d.code_reports ? html`<${CodeReports} project=${project} reports=${d.code_reports} />` : null}
    <${Timeline} project=${project} items=${d.timeline} />
    <${Questions} project=${project} questions=${d.questions} busy=${busy} guard=${guard} />
    ${made ? html`<${TrialRounds} project=${project} rounds=${d.trial_rounds} />
      <${Runs} runs=${d.runs} />` : null}
    <${Proposals} project=${project} proposals=${d.proposals} busy=${busy} guard=${guard} />
    <${Gates} d=${d} sessionKey=${s.key} busy=${busy} guard=${guard} />
    <${Artifacts} project=${project} artifacts=${d.artifacts} />
    ${d.pr_checks ? html`<${PrChecks} project=${project} checks=${d.pr_checks} />` : null}
  </div>`;
}
