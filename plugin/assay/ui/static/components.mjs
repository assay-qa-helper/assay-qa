// Shared pieces: data hooks, the top bar shell, dialogs, notices and pills. The TestList is in testlist.mjs.
// Actions are always <button> elements; links only navigate.
import {
  html, createContext, useContext, useEffect, useMemo, useRef, useState,
} from "./vendor/htm-preact-standalone.mjs";
import { get, subscribe, dataVersion, onStopped, fileUrl } from "./api.mjs";

export { html };

// ---- small helpers ----

export const enc = encodeURIComponent;

export function when(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return String(iso);
  return d.toLocaleString(undefined, { day: "numeric", month: "short", year: "numeric", hour: "2-digit",
                                       minute: "2-digit" });
}

export function plural(n, one, many) {
  return `${n} ${n === 1 ? one : (many || one + "s")}`;
}

// Re-renders the caller whenever a write succeeded anywhere on the page.
export function useDataVersion() {
  const [v, setV] = useState(dataVersion());
  useEffect(() => subscribe(({ version }) => setV(version)), []);
  return v;
}

// GET a path and keep its last good data while a newer request is in flight. `enabled` false skips the call.
export function useFetch(path, enabled = true) {
  const v = useDataVersion();
  const [state, setState] = useState({ data: null, error: null, loading: enabled });
  useEffect(() => {
    if (!enabled) {
      setState({ data: null, error: null, loading: false });
      return undefined;
    }
    let live = true;
    setState((s) => ({ ...s, loading: true }));
    get(path).then(
      (data) => live && setState({ data, error: null, loading: false }),
      (error) => live && setState((s) => ({ data: s.data, error, loading: false })),
    );
    return () => { live = false; };
  }, [path, enabled, v]);
  return state;
}

export function Loading({ state, children }) {
  if (state.error && !state.data) return html`<p class="error">${state.error.message}</p>`;
  if (!state.data) return html`<p class="muted">Loading…</p>`;
  return children;
}

// An old key (merged, folded or renumbered by an import) answers {redirect: new_key, project}; follow it to the
// record's page in the project it lives in now. Returns true while the page is only waiting to move.
export function useAliasRedirect(d, section) {
  const redirect = d && d.redirect;
  const project = d && d.project;
  useEffect(() => {
    if (redirect) location.replace(`#/p/${enc(project)}/${section}/${enc(redirect)}`);
  }, [redirect, project, section]);
  return Boolean(redirect);
}

export async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch (e) {
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.setAttribute("readonly", "");
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.select();
    let ok = false;
    try { ok = document.execCommand("copy"); } catch (e2) { ok = false; }
    ta.remove();
    return ok;
  }
}

// "Export .md": a button (actions are buttons) that saves the record's Markdown. The browser downloads it through a
// throwaway anchor; the server names the file.
export function ExportButton({ kind, id, version, label = "Export .md", disabled }) {
  const go = () => {
    const a = document.createElement("a");
    a.setAttribute("href", fileUrl(`/api/export/${enc(kind)}/${enc(id)}`) + (version ? `?v=${version}` : ""));
    a.setAttribute("download", "");
    document.body.appendChild(a);
    a.click();
    a.remove();
  };
  return html`<button type="button" class="btn" disabled=${disabled} onClick=${go}>${label}</button>`;
}

// ---- notices (short messages after an action) ----

let pushNotice = null;

export function notify(text, kind = "ok") {
  if (pushNotice) pushNotice({ text, kind, id: Math.random() });
}

export function NoticeHost() {
  const [items, setItems] = useState([]);
  useEffect(() => {
    pushNotice = (n) => {
      setItems((xs) => [...xs, n]);
      setTimeout(() => setItems((xs) => xs.filter((x) => x.id !== n.id)), n.kind === "bad" ? 9000 : 4000);
    };
    return () => { pushNotice = null; };
  }, []);
  return html`<div class="notices" role="status" aria-live="polite">
    ${items.map((n) => html`<div key=${n.id} class=${"notice " + n.kind}>${n.text}</div>`)}
  </div>`;
}

// Runs an action; shows its error (each bulk error names the test) instead of throwing.
export async function attempt(fn) {
  try {
    return await fn();
  } catch (e) {
    if (e && e.code !== "stopped" && e.code !== "unauthorized") notify(e.message || String(e), "bad");
    return undefined;
  }
}

// ---- dialogs ----

let setDialog = null;

export function DialogHost() {
  const [d, setD] = useState(null);
  useEffect(() => {
    setDialog = setD;
    return () => { setDialog = null; };
  }, []);
  useEffect(() => {
    if (!d) return undefined;
    const onKey = (e) => { if (e.key === "Escape") d.close(null); };
    const onNav = () => d.close(null); // a dialog belongs to its page: going elsewhere (e.g. Back) cancels it
    window.addEventListener("keydown", onKey);
    window.addEventListener("hashchange", onNav);
    return () => {
      window.removeEventListener("keydown", onKey);
      window.removeEventListener("hashchange", onNav);
    };
  }, [d]);
  if (!d) return null;
  const onBackdrop = (e) => { if (e.target === e.currentTarget) d.close(null); };
  return html`<div class="overlay" onClick=${onBackdrop}>
    <div class=${"dialog" + (d.wide ? " wide" : "")} role="dialog" aria-modal="true">${d.body}</div>
  </div>`;
}

let openClose = null; // the close of the dialog on screen; a new dialog settles the old one's promise with null

// opts.wide: a wider dialog (one holding a test list).
export function openDialog(Body, props, opts = {}) {
  return new Promise((resolve) => {
    if (!setDialog) { resolve(null); return; }
    if (openClose) openClose(null);
    let done = false;
    const close = (value) => {
      if (done) return;
      done = true;
      if (openClose === close) { openClose = null; setDialog(null); }
      resolve(value);
    };
    openClose = close;
    setDialog({ close, wide: !!opts.wide, body: html`<${Body} ...${props} close=${close} />` });
  });
}

function Autofocus({ children }) {
  const ref = useRef(null);
  useEffect(() => {
    const el = ref.current && ref.current.querySelector("input, select, textarea, button.primary");
    if (el) el.focus();
  }, []);
  return html`<div ref=${ref}>${children}</div>`;
}

function ConfirmBody({ title, message, okLabel, danger, close }) {
  return html`<${Autofocus}>
    <h3>${title}</h3>
    <p>${message}</p>
    <div class="dialog-buttons">
      <button type="button" class="btn" onClick=${() => close(false)}>Cancel</button>
      <button type="button" class=${"btn primary" + (danger ? " danger" : "")} onClick=${() => close(true)}>
        ${okLabel || "OK"}</button>
    </div>
  <//>`;
}

export function confirmDialog(opts) {
  return openDialog(ConfirmBody, opts).then((v) => v === true);
}

function TextBody({ title, label, okLabel, placeholder, multiline, close }) {
  const [text, setText] = useState("");
  const submit = (e) => {
    e.preventDefault();
    if (text.trim()) close(text.trim());
  };
  return html`<${Autofocus}><form onSubmit=${submit}>
    <h3>${title}</h3>
    <label class="field">${label}
      ${multiline
        ? html`<textarea rows="3" aria-label=${title} value=${text} placeholder=${placeholder || ""}
                         onInput=${(e) => setText(e.target.value)}></textarea>`
        : html`<input aria-label=${title} value=${text} placeholder=${placeholder || ""}
                      onInput=${(e) => setText(e.target.value)} />`}
    </label>
    <div class="dialog-buttons">
      <button type="button" class="btn" onClick=${() => close(null)}>Cancel</button>
      <button type="submit" class="btn primary" disabled=${!text.trim()}>${okLabel || "OK"}</button>
    </div>
  </form><//>`;
}

export function textDialog(opts) {
  return openDialog(TextBody, opts);
}

// Pick one of `options` [{value, label, detail}], or (with newLabel) name a new one. Resolves to {value} or {name}.
function PickBody({ title, options, okLabel, newLabel, emptyText, close }) {
  const [value, setValue] = useState(options.length ? options[0].value : "");
  const [name, setName] = useState("");
  const useNew = !options.length || value === "__new__";
  const ok = useNew ? name.trim() : value;
  const submit = (e) => {
    e.preventDefault();
    if (!ok) return;
    close(useNew ? { name: name.trim() } : { value });
  };
  return html`<${Autofocus}><form onSubmit=${submit}>
    <h3>${title}</h3>
    ${!options.length && emptyText ? html`<p class="muted">${emptyText}</p>` : null}
    ${options.length ? html`<div class="choices" role="radiogroup">
      ${options.map((o) => html`<label key=${o.value} class="choice">
        <input type="radio" name="pick" value=${o.value} checked=${value === o.value}
               onChange=${() => setValue(o.value)} />
        <span><b>${o.label}</b> ${o.detail ? html`<span class="muted">${o.detail}</span>` : null}</span>
      </label>`)}
      ${newLabel ? html`<label class="choice">
        <input type="radio" name="pick" value="__new__" checked=${value === "__new__"}
               onChange=${() => setValue("__new__")} />
        <span>${newLabel}</span></label>` : null}
    </div>` : null}
    ${newLabel && useNew ? html`<label class="field">Name
      <input value=${name} onInput=${(e) => setName(e.target.value)} /></label>` : null}
    <div class="dialog-buttons">
      <button type="button" class="btn" onClick=${() => close(null)}>Cancel</button>
      <button type="submit" class="btn primary" disabled=${!ok}>${okLabel || "OK"}</button>
    </div>
  </form><//>`;
}

export function pickDialog(opts) {
  return openDialog(PickBody, opts);
}

// A name and an optional description (New set, Rename, New plan). Resolves to {name, description} or null.
function NameBody({ title, okLabel, name: name0, description: desc0, close }) {
  const [name, setName] = useState(name0 || "");
  const [description, setDescription] = useState(desc0 || "");
  const submit = (e) => {
    e.preventDefault();
    if (name.trim()) close({ name: name.trim(), description: description.trim() });
  };
  return html`<${Autofocus}><form onSubmit=${submit}>
    <h3>${title}</h3>
    <label class="field">Name <input aria-label="Name" value=${name} onInput=${(e) => setName(e.target.value)} /></label>
    <label class="field">Description (optional)
      <textarea rows="2" aria-label="Description" value=${description}
                onInput=${(e) => setDescription(e.target.value)}></textarea></label>
    <div class="dialog-buttons">
      <button type="button" class="btn" onClick=${() => close(null)}>Cancel</button>
      <button type="submit" class="btn primary" disabled=${!name.trim()}>${okLabel || "Save"}</button>
    </div>
  </form><//>`;
}

export function nameDialog(opts) {
  return openDialog(NameBody, opts);
}

// Copy one fixed chat line (e.g. "rerun the failures of ACME-E3").
function CopyLineBody({ title, line, note, close }) {
  const [copied, setCopied] = useState(null);
  const submit = async (e) => {
    e.preventDefault();
    setCopied(await copyText(line));
  };
  return html`<${Autofocus}><form onSubmit=${submit}>
    <h3>${title}</h3>
    <p class="muted">${note || "Paste it into Claude Code; the run starts and is approved there, not here."}</p>
    <input class="command" readonly value=${line} onFocus=${(e) => e.target.select()} />
    ${copied === true ? html`<p class="ok">Copied.</p>` : null}
    ${copied === false ? html`<p class="warn">Copying is blocked here; select the line above and copy it.</p>` : null}
    <div class="dialog-buttons">
      <button type="button" class="btn" onClick=${() => close(null)}>Close</button>
      <button type="submit" class="btn primary">Copy</button>
    </div>
  </form><//>`;
}

export function copyLine(opts) {
  return openDialog(CopyLineBody, opts);
}

// "Copy run command": the chat line to paste into Claude Code. The UI never runs anything itself.
function RunCommandBody({ subject, environments, close }) {
  const [env, setEnv] = useState(environments.length ? environments[0] : "");
  const [copied, setCopied] = useState(null);
  const line = `run ${subject} on ${env.trim() || "<environment>"}`;
  const submit = async (e) => {
    e.preventDefault();
    if (!env.trim()) return;
    setCopied(await copyText(line));
  };
  return html`<${Autofocus}><form onSubmit=${submit}>
    <h3>Copy run command</h3>
    <p class="muted">Paste it into Claude Code; the run starts and is approved there, not here.</p>
    <label class="field">Environment
      ${environments.length
        ? html`<select value=${env} onChange=${(e) => { setEnv(e.target.value); setCopied(null); }}>
            ${environments.map((x) => html`<option key=${x} value=${x}>${x}</option>`)}</select>`
        : html`<input value=${env} placeholder="staging" onInput=${(e) => { setEnv(e.target.value); setCopied(null); }} />`}
    </label>
    <input class="command" readonly value=${line} onFocus=${(e) => e.target.select()} />
    ${copied === true ? html`<p class="ok">Copied.</p>` : null}
    ${copied === false ? html`<p class="warn">Copying is blocked here; select the line above and copy it.</p>` : null}
    <div class="dialog-buttons">
      <button type="button" class="btn" onClick=${() => close(null)}>Close</button>
      <button type="submit" class="btn primary" disabled=${!env.trim()}>Copy</button>
    </div>
  </form><//>`;
}

// subject: "tests ACME-T1 ACME-T2", "plan ACME-P1", "set ACME-S1"...
export function copyRunCommand(subject, environments) {
  return openDialog(RunCommandBody, { subject, environments: environments || [] });
}

// ---- evidence: thumbnails, the strip under a question and its viewer (shared with the run page) ----

export function kindOf(ev) {
  if (ev.media_type.startsWith("image/")) return "image";
  if (ev.media_type.startsWith("video/")) return "video";
  if (/console/i.test(ev.label)) return "console";
  if (/network|har\b|requests/i.test(ev.label)) return "network";
  return "file";
}

// A screenshot thumbnail; it opens the viewer at this image.
export function Shot({ ev, onOpen, title }) {
  const src = fileUrl(`/api/evidence/${enc(ev.id)}`);
  return html`<figure class="shot"><button type="button" class="shot-btn" title=${title || ev.label}
      onClick=${() => onOpen && onOpen(ev)}>
    <img src=${src} alt=${ev.label} loading="lazy" /><span class="muted small">${ev.label}</span></button></figure>`;
}

// The title of an evidence item: its label, plus "step N" when it belongs to a step.
export function evidenceTitle(ev) {
  return ev.step !== null && ev.step !== undefined ? `${ev.label} (step ${ev.step})` : ev.label;
}

// A plain full-screen viewer over images: previous/next, Esc closes.
export function EvidenceViewer({ items, start, onClose }) {
  const [at, setAt] = useState(Math.min(Math.max(start || 0, 0), items.length - 1));
  const go = (d) => setAt((i) => Math.min(Math.max(i + d, 0), items.length - 1));
  useEffect(() => {
    const onKey = (e) => {
      if (e.key === "ArrowRight") go(1);
      else if (e.key === "ArrowLeft") go(-1);
      else if (e.key === "Escape") onClose();
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, []);
  const ev = items[at];
  if (!ev) return null;
  return html`<div class="carousel" role="dialog" aria-modal="true" aria-label="Evidence">
    <div class="carousel-bar"><span class="muted small">Evidence ${at + 1} of ${items.length}</span>
      <button type="button" class="btn" onClick=${onClose}>Close</button></div>
    <div class="carousel-stage">
      <button type="button" class="btn" aria-label="Previous evidence" disabled=${at === 0} onClick=${() => go(-1)}>‹</button>
      <img src=${fileUrl(`/api/evidence/${enc(ev.id)}`)} alt=${ev.label} />
      <button type="button" class="btn" aria-label="Next evidence" disabled=${at === items.length - 1}
        onClick=${() => go(1)}>›</button>
    </div>
    <div class="carousel-caption"><b>${evidenceTitle(ev)}</b></div>
  </div>`;
}

// The evidence behind a question: images as thumbnails, other kinds as labelled chips (page HTML opens the sandboxed
// view in a tab of its own, never through /api/evidence), "+N more" expands the rest.
export function EvidenceStrip({ items, max = 6 }) {
  const [all, setAll] = useState(false);
  const [viewer, setViewer] = useState(null);
  if (!items || !items.length) return null;
  const shown = all ? items : items.slice(0, max);
  const images = items.filter((e) => e.media_type.startsWith("image/"));
  const openShot = (ev) => setViewer(Math.max(0, images.findIndex((i) => i.id === ev.id)));
  return html`<div class="evidence-strip">
    ${shown.map((ev) => {
      const title = evidenceTitle(ev);
      if (ev.media_type.startsWith("image/")) return html`<${Shot} key=${ev.id} ev=${ev} title=${title} onOpen=${openShot} />`;
      const href = ev.kind === "page_html" ? fileUrl(`/api/evidence/${enc(ev.id)}/view`) : fileUrl(`/api/evidence/${enc(ev.id)}`);
      return html`<a key=${ev.id} class="chip" href=${href} target="_blank" rel="noopener" title=${title}>
        ${ev.kind === "page_html" ? "Page HTML" : kindOf(ev)}: ${ev.label}</a>`;
    })}
    ${!all && items.length > max ? html`<button type="button" class="chip" onClick=${() => setAll(true)}>+${items.length - max} more</button>` : null}
    ${viewer !== null ? html`<${EvidenceViewer} items=${images} start=${viewer} onClose=${() => setViewer(null)} />` : null}
  </div>`;
}

// ---- the database badge in the top bar ----

export function dbHost(url) {
  const rest = String(url || "").replace(/^[a-z+]+:\/\//i, "").replace(/^[^@/]*@/, "");
  return rest.split(/[:/]/)[0];
}

function DbBadge() {
  const db = useFetch(`/api/db`);
  if (db.error && !db.data) return html`<span class="error" title=${db.error.message}>DB: unavailable</span>`;
  if (!db.data) return null;
  const d = db.data;
  const mb = (n) => `${(n / (1024 * 1024)).toFixed(1)} MB`;
  const tip = `schema ${d.schema_version}${d.latest_schema !== undefined ? ` of ${d.latest_schema}` : ""} · ${mb(d.size_bytes || 0)}`
    + (d.blob_bytes ? ` (evidence ${mb(d.blob_bytes)})` : "");
  return html`<span class="muted db-badge" title=${tip}>${d.mode === "remote" ? `DB: remote · ${dbHost(d.url)}` : "DB: local"}</span>`;
}

// ---- after a database switch ----

// The address of the database this browser last saw is kept in localStorage; when it differs, the same summary
// `assay db use` printed is shown once (projects here, projects left, the commands that would bring them over).
const LAST_DB = "assay.lastDb";

function lastDb() {
  try { return localStorage.getItem(LAST_DB); } catch { return null; }
}

function rememberDb(url) {
  try { localStorage.setItem(LAST_DB, url); } catch { /* the summary then shows again next time */ }
}

function ProjectLines({ title, projects }) {
  if (!projects.length) return html`<p class="muted">${title}: no projects</p>`;
  return html`<div><b>${title}</b><ul>${projects.map((p) => html`<li key=${p.key}>${p.key} · ${p.name}
    <span class="muted">· ${p.tests} tests · ${p.knowledge} knowledge${p.archived ? ` · archived${p.archive_note ? ` (${p.archive_note})` : ""}` : ""}</span></li>`)}</ul></div>`;
}

function DbSwitchReport({ url, onClose }) {
  const state = useFetch(`/api/db/report`);
  const r = state.data;
  return html`<div class="banner switched" role="note">
    <b>The database changed.</b> Now using <code>${url}</code>. Nothing was copied.
    ${r ? html`
      ${r.active_project_missing ? html`<p class="error">The active project does not exist in this database; choose one with: <code>assay project use KEY</code></p>` : null}
      <${ProjectLines} title="Projects here" projects=${r.projects.here} />
      ${r.left_unreadable ? html`<p class="muted">${r.left_unreadable}</p>`
        : html`<${ProjectLines} title="Projects in the database you left" projects=${r.projects.left} />`}
      ${r.suggestions.length ? html`<div><b>To bring them over (a dry run changes nothing):</b>
        <ul>${r.suggestions.map((s) => html`<li key=${s}><code>${s}</code></li>`)}</ul></div>` : null}`
      : state.error ? html`<p class="muted">${state.error.message}</p>` : null}
    <button type="button" class="btn" onClick=${onClose}>Dismiss</button>
  </div>`;
}

function DbSwitchSummary() {
  const db = useFetch(`/api/db`);
  const [dismissed, setDismissed] = useState(false);
  const url = db.data ? db.data.url : null;
  const last = url ? lastDb() : null;
  useEffect(() => { if (url && last === null) rememberDb(url); }, [url, last]);
  if (!url || dismissed || last === null || last === url) return null;
  return html`<${DbSwitchReport} url=${url} onClose=${() => { rememberDb(url); setDismissed(true); }} />`;
}

// ---- the project context the shell provides ----

export const ProjectCtx = createContext({ key: null, name: null, environments: [], summary: null, user: null });

export function useProject() {
  return useContext(ProjectCtx);
}

// ---- the top bar and the page frame ----

function StoppedBanner() {
  const [stopped, setStopped] = useState(false);
  useEffect(() => onStopped(() => setStopped(true)), []);
  if (!stopped) return null;
  return html`<div class="banner" role="alert">Assay UI stopped or signed out — run <code>assay ui</code> again</div>`;
}

const TABS = [
  ["tests", "Tests"], ["areas", "Areas"], ["knowledge", "Knowledge"], ["sets", "Sets"], ["plans", "Plans"], ["executions", "Executions"],
  ["bugs", "Bugs"], ["sessions", "Sessions"], ["approvals", "Approvals"],
];

function TabCount({ id, summary }) {
  if (!summary) return null;
  if (id === "executions") {
    return html`<span class="count">${summary.executions}</span>
      ${summary.open_executions ? html`<span class="warn"> · ${summary.open_executions} open</span>` : null}
      ${summary.trial_rounds ? html`<span class="count"> · ${summary.trial_rounds} trial</span>` : null}`;
  }
  if (id === "approvals") {
    return summary.approvals ? html`<span class="badge-red">${summary.approvals}</span>` : html`<span class="count">0</span>`;
  }
  if (summary[id] === undefined) return null; // Areas has no count in the summary
  return html`<span class="count">${summary[id]}</span>`;
}

export function Shell({ project, tab, children }) {
  const projects = useFetch(`/api/projects`);
  const sum = useFetch(`/api/p/${enc(project || "")}/summary`, !!project);
  const list = (projects.data && projects.data.projects) || [];
  const user = projects.data ? projects.data.user : null;
  const summary = sum.data ? sum.data.summary : null;
  const ctx = useMemo(() => ({
    key: project,
    name: sum.data ? sum.data.project.name : null,
    environments: sum.data ? sum.data.environments : [],
    summary,
    user,
    archived: !!(sum.data && sum.data.project.archived_at),
  }), [project, sum.data, user]);
  const archived = ctx.archived;
  const archiveNote = sum.data ? sum.data.project.archive_note : null;
  const onSwitch = (e) => {
    const key = e.target.value;
    location.hash = key ? `#/p/${enc(key)}/tests` : "#/";
  };
  useEffect(() => {
    document.title = project ? `${project} · Assay` : "Assay";
  }, [project]);
  return html`<${ProjectCtx.Provider} value=${ctx}>
    <${StoppedBanner} />
    <header class="topbar">
      <a class="brand" href="#/">Assay</a>
      <select class="switcher" aria-label="Project" value=${project || ""} onChange=${onSwitch}>
        <option value="">All projects</option>
        ${list.map((p) => html`<option key=${p.key} value=${p.key}>${p.key} · ${p.name}</option>`)}
        ${project && archived && !list.some((p) => p.key === project)
          ? html`<option value=${project}>${project} · ${ctx.name} (archived)</option>` : null}
      </select>
      ${project ? html`<nav class="tabs">
        ${TABS.map(([id, label]) => html`<a key=${id} href=${`#/p/${enc(project)}/${id}`}
            class=${"tab" + (tab === id ? " active" : "")} aria-current=${tab === id ? "page" : null}>
            <b>${label}</b> <${TabCount} id=${id} summary=${summary} /></a>`)}
      </nav>` : null}
      <span class="spacer"></span>
      <${DbBadge} />
      ${user ? html`<span class="muted">${user}</span>` : null}
    </header>
    <${DbSwitchSummary} />
    ${archived ? html`<div class="banner archived" role="note"><b>Archived, read-only.</b>
      ${archiveNote ? ` ${archiveNote}` : ""} Unarchive it in Claude Code to change anything.</div>` : null}
    <main>${sum.error && !sum.data ? html`<p class="error">${sum.error.message}</p>`
      : archived ? html`<fieldset class="readonly" disabled>${children}</fieldset>` : children}</main>
    <${NoticeHost} />
    <${DialogHost} />
  <//>`;
}

// ---- pills and cells ----

export function Verdict({ last, project }) {
  if (!last || !last.verdict) return html`<span class="muted">○ not run</span>`;
  const cls = { pass: "ok", fail: "bad", blocked: "warn" }[last.verdict] || "muted";
  return html`<span class=${cls}>● ${last.verdict}</span>${last.execution && project
    ? html` <span class="muted">·</span> <a href=${`#/p/${enc(project)}/executions/${enc(last.execution)}`}>${last.execution}</a>`
    : null}`;
}

// Official verdicts, and the trial verdicts of a draft tried before approval.
const VERDICT_CLASS = { pass: "ok", fail: "bad", blocked: "warn", runnable: "ok", mismatch: "bad", not_runnable: "warn" };

export function verdictClass(verdict) {
  return VERDICT_CLASS[verdict] || "muted";
}

// "26 pass · 3 fail · 1 blocked · 2 not run" from a list of verdicts (null counts as not run).
export function countLine(verdicts) {
  const n = { pass: 0, fail: 0, blocked: 0, data_issue: 0, not_run: 0 };
  for (const v of verdicts) n[v && v in n ? v : "not_run"] += 1;
  const parts = [["pass", "pass"], ["fail", "fail"], ["blocked", "blocked"], ["data_issue", "Data issue"],
                 ["not_run", "not run"]]
    .filter(([k]) => n[k]).map(([k, label]) => html`<span class=${verdictClass(k)}>${n[k]} ${label}</span>`);
  if (!parts.length) return html`<span class="muted">no tests</span>`;
  return parts.reduce((acc, p, i) => (i ? [...acc, " · ", p] : [p]), []);
}

// A one-at-a-time guard for a page's action buttons: busy stays true until the dialog closes and the request answers.
export function useGuard() {
  const [busy, setBusy] = useState(false);
  const guard = (fn) => async () => {
    if (busy) return;
    setBusy(true);
    try {
      await attempt(fn);
    } finally {
      setBusy(false);
    }
  };
  return [busy, guard];
}

export const markLabel = (label) => String(label || "").replace(/_/g, " ");

// The open pair marks on an item (a test or a knowledge item): what the other one is, why, and a way to the mark page.
export function PairMarkBadges({ project, kind, marks }) {
  if (!marks || !marks.length) return null;
  return html`<div class="pair-marks">${marks.map((m) => html`<div class="card mark-badge" key=${m.id}>
    <span class="pill warn">${markLabel(m.label)}</span> with
    <a href=${kind === "test" ? `#/p/${enc(project)}/tests/${enc(m.other_key || "")}`
      : `#/p/${enc(project)}/knowledge/${enc(m.other)}`}>${m.other_title || m.other_key || m.other}</a>
    ${m.reason ? html`<span class="muted"> · ${m.reason}</span>` : null}
    <a href=${`#/p/${enc(project)}/marks/${enc(m.id)}`}> Review the pair</a></div>`)}</div>`;
}

export function Marks({ marks }) {
  if (!marks) return null;
  return html`${marks.obsolete ? html`<span class="pill grey">obsolete</span> ` : null}${marks.needs_change
    ? html`<span class="pill warn">needs change</span> <span class="muted note">“${marks.needs_change.note}”</span>`
    : null}`;
}

// A test-management link: the tool's key, as an anchor when the tool's address for it is known.
export function TmLink({ link }) {
  const text = `${link.tool} ${link.tool_key}`;
  return link.tool_url
    ? html`<a href=${link.tool_url} target="_blank" rel="noopener noreferrer" title="Open in the tool">${text} ↗</a>`
    : html`<span>${text}</span>`;
}
