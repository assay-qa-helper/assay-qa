// Home (projects), the Tests page (group-by panel + TestList) and the test detail page.
import { useEffect, useState } from "./vendor/htm-preact-standalone.mjs";
import { post } from "./api.mjs";
import {
  html, enc, when, useFetch, useProject, useAliasRedirect, Loading, Marks, PairMarkBadges, attempt, notify, confirmDialog, copyRunCommand, openDialog,
  TmLink,
} from "./components.mjs";
import { TestList, EMPTY_FILTER, bulk, pickCollection, pickArea, needsChangeNote } from "./testlist.mjs";
import { TrialRunList } from "./pages-executions.mjs";
import { DiffersMarker } from "./pages-run.mjs";
import { BugTable } from "./pages-bugs.mjs";
import { EvidenceBlock, useRefs } from "./refs.mjs";

// ---- #/ home ----

export function HomePage() {
  const [archived, setArchived] = useState(false);
  const state = useFetch(`/api/projects?archived=${archived ? 1 : 0}`);
  const projects = state.data ? state.data.projects : [];
  const hidden = state.data ? state.data.archived_count || 0 : 0;
  useEffect(() => {
    // one project and nothing archived to show: straight to it (archived ones keep the picker, with its toggle)
    if (projects.length === 1 && !archived && !hidden) location.replace(`#/p/${enc(projects[0].key)}/tests`);
  }, [projects.length, archived, hidden]);
  return html`<${Loading} state=${state}>
    <div class="headline"><h1>Projects</h1>
      ${hidden || archived ? html`<button type="button" class="btn" aria-pressed=${archived}
        onClick=${() => setArchived(!archived)}>${archived ? "Hide archived" : "Show archived"}</button>` : null}</div>
    ${projects.length ? html`<table class="tbl">
      <thead><tr><th>Project</th><th>Tests</th><th>Open executions</th><th>Waiting approvals</th>
        <th>Last activity</th></tr></thead>
      <tbody>${projects.map((p) => html`<tr key=${p.key}>
        <td><a href=${`#/p/${enc(p.key)}/tests`}><b>${p.key}</b> · ${p.name}</a>${p.archived
          ? html` <span class="pill grey small" title=${p.archive_note || ""}>archived</span>` : null}</td>
        <td>${p.tests}</td>
        <td>${p.open_executions ? html`<span class="warn">${p.open_executions}</span>` : 0}</td>
        <td>${p.approvals ? html`<span class="badge-red">${p.approvals}</span>` : 0}</td>
        <td class="muted">${when(p.last_activity) || "—"}</td>
      </tr>`)}</tbody>
    </table>` : html`<p class="muted">No projects yet. Create one in Claude Code.</p>`}
  <//>`;
}

// ---- #/p/KEY/tests ----

const GROUPS = [["area", "Area"], ["set", "Set"], ["plan", "Plan"], ["none", "None"]];
// The Tests page's search, filters and grouping survive a visit to a test and back.
const remembered = new Map();

function GroupPanel({ project, group, groupKey, filter, onGroup, onGroupKey }) {
  const { summary } = useProject();
  const params = new URLSearchParams({ group });
  for (const k of ["q", "status", "marks", "last"]) if (filter[k]) params.set(k, filter[k]);
  const groups = useFetch(`/api/p/${enc(project)}/groups?${params}`, group !== "none");
  const searching = !!(filter.q || "").trim();
  return html`<aside class="groups">
    <div class="label">Group by</div>
    <div class="seg" role="group" aria-label="Group by">
      ${GROUPS.map(([id, label]) => html`<button type="button" key=${id}
          class=${"btn small" + (group === id ? " on" : "")} aria-pressed=${group === id}
          onClick=${() => onGroup(id)}>${label}</button>`)}
    </div>
    ${group === "none" ? html`<p class="muted small">A flat list of every test, by key.</p>` : html`
      <button type="button" class=${"group" + (!groupKey ? " on" : "")} onClick=${() => onGroupKey(null)}>
        <b>All tests</b> <span class="muted">${summary ? summary.tests : ""}</span></button>
      ${(groups.data ? groups.data.groups : []).map((g) => html`<button type="button" key=${g.key}
          class=${"group" + (groupKey === g.key ? " on" : "") + (!g.count && !g.matches ? " empty" : "")}
          onClick=${() => onGroupKey(g.key)}>
          <span>${g.name || g.key}</span>
          <span class="muted">${g.count}${searching && g.matches
            ? ` · ${g.matches} match` : ""}</span></button>`)}
      ${groups.data && !groups.data.groups.length ? html`<p class="muted small">No ${group}s yet.</p>` : null}
    `}
  </aside>`;
}

export function TestsPage({ project }) {
  const saved = remembered.get(project) || { group: "area", groupKey: null, filter: EMPTY_FILTER };
  const [group, setGroup] = useState(saved.group);
  const [groupKey, setGroupKey] = useState(saved.groupKey);
  const [filter, setFilter] = useState(saved.filter);
  useEffect(() => { remembered.set(project, { group, groupKey, filter }); }, [project, group, groupKey, filter]);
  const fetchParams = group === "none" ? { group: "none" } : { group, group_key: groupKey };
  return html`<div class="split">
    <${GroupPanel} project=${project} group=${group} groupKey=${groupKey} filter=${filter}
      onGroup=${(g) => { setGroup(g); setGroupKey(null); }} onGroupKey=${setGroupKey} />
    <section class="grow">
      <${TestList} project=${project} fetchParams=${fetchParams} filter=${filter} onFilterChange=${setFilter}
        actions=${[bulk.addToSet, bulk.addToPlan, bulk.addArea(), bulk.markObsolete, bulk.markNeedsChange,
                   bulk.copyRunCommand]} />
    </section>
  </div>`;
}

// ---- #/p/KEY/tests/T ----

function VersionHeader({ test, versions }) {
  const others = versions.filter((v) => v.version !== test.version).sort((a, b) => b.version - a.version);
  return html`<span class="pill">v${test.version} ${test.status}</span>
    ${others.length ? html` <span class="muted">${others.map((v) => `v${v.version} ${v.status}`).join(" · ")}</span>` : null}`;
}

// Where the test came from: "From S (how it is known)", "probably from S (by time)" or "origin not recorded".
function Origin({ project, test }) {
  if (!test.origin_session || test.provenance === "unknown") return "origin not recorded";
  const link = html`<a href=${`#/p/${enc(project)}/sessions/${enc(test.origin_session)}`}>${test.origin_session}</a>`;
  if (test.provenance === "inferred") return html`probably from ${link} (by time)`;
  return html`From ${link} (${test.provenance})`;
}

function Basis({ step }) {
  if (step.basis === "observed") {
    return html`<span class="pill warn" title="Describes what the app does today; it may include bugs">observed only</span>`;
  }
  if (step.basis === "imported") {
    return html`<span class="pill" title="The test-management tool's own text, as imported">from the tool</span>`;
  }
  const quote = step.citation ? step.citation.split("::").slice(1).join("::") : "";
  return html`<span class="pill" title=${quote || "Backed by knowledge, docs or an answer"}>rule${quote ? " · cited" : ""}</span>`;
}

function StepsTab({ test }) {
  return html`${test.preconditions ? html`<p><b>Preconditions:</b> ${test.preconditions}</p>` : null}
    <table class="tbl">
      <thead><tr><th>#</th><th>Action</th><th>Expected</th><th>Basis</th></tr></thead>
      <tbody>${test.steps.map((s, i) => html`<tr key=${i}>
        <td>${i + 1}</td><td>${s.app ? `[${s.app}] ` : ""}${s.action}</td><td>${s.expected}</td><td><${Basis} step=${s} /></td></tr>`)}</tbody>
    </table>`;
}

// A diff by longest common subsequence, so an inserted item shows as one added row. `sig` says what makes two items the
// same (default: the item itself, e.g. a line of text). Each row is {op: same | added | removed, step: the item, at}.
export function diffLines(a, b, sig = (x) => String(x)) {
  const n = a.length;
  const m = b.length;
  const L = Array.from({ length: n + 1 }, () => new Array(m + 1).fill(0));
  for (let i = n - 1; i >= 0; i -= 1) {
    for (let j = m - 1; j >= 0; j -= 1) {
      L[i][j] = sig(a[i]) === sig(b[j]) ? L[i + 1][j + 1] + 1 : Math.max(L[i + 1][j], L[i][j + 1]);
    }
  }
  const out = [];
  let i = 0;
  let j = 0;
  while (i < n || j < m) {
    if (i < n && j < m && sig(a[i]) === sig(b[j])) { out.push({ op: "same", step: b[j], at: j + 1 }); i += 1; j += 1; }
    else if (j < m && (i >= n || L[i][j + 1] >= L[i + 1][j])) { out.push({ op: "added", step: b[j], at: j + 1 }); j += 1; }
    else { out.push({ op: "removed", step: a[i], at: null }); i += 1; }
  }
  return out;
}

// A step diff: steps are the same when app, action, expected and basis match.
function diffSteps(a, b) {
  return diffLines(a, b, (s) => `${s.app || ""}\u0000${s.action}\u0000${s.expected}\u0000${s.basis}`);
}

function FieldChange({ label, from, to }) {
  if ((from || "") === (to || "")) return null;
  return html`<tr><th>${label}</th><td class="removed">${from || "—"}</td><td class="added">${to || "—"}</td></tr>`;
}

function ChangesTab({ testKey, versions, latest }) {
  const nums = versions.map((v) => v.version);
  const [to, setTo] = useState(latest);
  const [from, setFrom] = useState(nums.length > 1 ? latest - 1 : latest);
  const a = useFetch(`/api/tests/${enc(testKey)}/versions/${from}`);
  const b = useFetch(`/api/tests/${enc(testKey)}/versions/${to}`);
  if (nums.length < 2) return html`<p class="muted">Only one version so far.</p>`;
  const pick = (value, set) => html`<select value=${value} onChange=${(e) => set(Number(e.target.value))}>
    ${versions.map((v) => html`<option key=${v.version} value=${v.version}>v${v.version} ${v.status}</option>`)}</select>`;
  const ready = a.data && b.data;
  const A = ready && a.data.test;
  const B = ready && b.data.test;
  const rows = ready ? diffSteps(A.steps, B.steps) : [];
  // The single area of versions from before areas became memberships: compared only while the newer version still
  // has one. A newer version without it moved its areas to memberships (shown under Area changes), not out of an area.
  const showArea = ready && !!(A.version > B.version ? A : B).area_ref;
  return html`<div class="row">Compare ${pick(from, setFrom)} → ${pick(to, setTo)}</div>
    ${ready ? html`
      <table class="tbl fields"><tbody>
        <${FieldChange} label="Title" from=${A.title} to=${B.title} />
        <${FieldChange} label="Preconditions" from=${A.preconditions} to=${B.preconditions} />
        <${FieldChange} label="Story" from=${A.story_ref} to=${B.story_ref} />
        ${showArea ? html`<${FieldChange} label="Area" from=${A.area_ref} to=${B.area_ref} />` : null}
      </tbody></table>
      <table class="tbl">
        <thead><tr><th></th><th>#</th><th>Action</th><th>Expected</th><th>Basis</th></tr></thead>
        <tbody>${rows.map((r, i) => html`<tr key=${i} class=${r.op}>
          <td>${{ same: "", added: "+", removed: "−" }[r.op]}</td><td>${r.at || ""}</td>
          <td>${r.step.action}</td><td>${r.step.expected}</td><td><${Basis} step=${r.step} /></td></tr>`)}</tbody>
      </table>
      ${rows.every((r) => r.op === "same") ? html`<p class="muted">The steps are the same.</p>` : null}`
    : html`<p class="muted">Loading…</p>`}`;
}

function ExecutionsTab({ project, executions }) {
  if (!executions.length) return html`<p class="muted">Not in any execution yet.</p>`;
  const cls = { pass: "ok", fail: "bad", blocked: "warn" };
  return html`<table class="tbl">
    <thead><tr><th>Execution</th><th>Version</th><th>Result</th><th>Runs</th><th>Started</th></tr></thead>
    <tbody>${executions.map((e) => html`<tr key=${e.execution}>
      <td><a href=${`#/p/${enc(project)}/executions/${enc(e.execution)}`}>${e.execution}</a>
        ${e.parent ? html` <span class="muted">rerun of ${e.parent}</span>` : null}</td>
      <td>v${e.version}</td>
      <td><${DiffersMarker} verdict=${e.verdict} /><span class=${cls[e.verdict] || "muted"}>${e.verdict ? e.verdict.replace("_", " ") : "not run"}</span></td>
      <td>${e.run_ids.length}${e.run_ids.length ? html` <a class="runlink" href=${`#/runs/${enc(e.run_ids[e.run_ids.length - 1])}`} target="_blank"
        rel="noopener">Open run ↗</a>` : null}</td>
      <td class="muted">${when(e.created_at)}</td></tr>`)}</tbody>
  </table>`;
}

function KnowledgeTab({ knowledge }) {
  if (!knowledge.length) return html`<p class="muted">This version cites no knowledge.</p>`;
  return knowledge.map((k) => html`<div class="card" key=${k.id}>
    <div class="row"><b>${k.title}</b><span class="pill">${k.type.replace("_", " ")}</span>
      <span class=${"pill" + (k.status === "proposed" ? " warn" : "")}>${k.status} v${k.version}</span></div>
    <p class="body">${k.body}</p></div>`);
}

// The user's own edit of a test: title, preconditions and steps (add, remove, reorder; each step's basis). Always a
// new version. Save approves it (their decision); Save as draft leaves it a draft. A step's citation is kept.
function EditTestBody({ test, close }) {
  const [title, setTitle] = useState(test.title);
  const [pre, setPre] = useState(test.preconditions || "");
  const [steps, setSteps] = useState(test.steps.map((s) => ({ ...s })));
  // Each change builds on the latest steps (several quick edits never undo one another).
  const put = (i, field, value) => setSteps((all) => all.map((s, j) => (j === i ? { ...s, [field]: value } : s)));
  const move = (i, by) => setSteps((all) => {
    const next = [...all];
    [next[i], next[i + by]] = [next[i + by], next[i]];
    return next;
  });
  const ok = !!title.trim() && steps.length > 0 && steps.every((s) => s.action.trim() && s.expected.trim());
  const done = (draft) => close({ title: title.trim(), preconditions: pre, draft,
    steps: steps.map((s) => ({ action: s.action, expected: s.expected, basis: s.basis || "rule",
                               citation: s.citation || null, ...(s.app ? { app: s.app } : {}) })) });
  return html`<form onSubmit=${(e) => { e.preventDefault(); if (ok) done(false); }}>
    <h3>Edit ${test.key} (v${test.version})</h3>
    <label class="field">Title <input aria-label="Title" value=${title} onInput=${(e) => setTitle(e.target.value)} />
    </label>
    <label class="field">Preconditions <textarea aria-label="Preconditions" rows="2" value=${pre}
      onInput=${(e) => setPre(e.target.value)}></textarea></label>
    <table class="tbl steps-edit">
      <thead><tr><th>#</th><th>Action</th><th>Expected</th><th>Basis</th><th></th></tr></thead>
      <tbody>${steps.map((s, i) => html`<tr key=${i}>
        <td>${i + 1}</td>
        <td><textarea aria-label=${`Action ${i + 1}`} rows="2" value=${s.action}
          onInput=${(e) => put(i, "action", e.target.value)}></textarea></td>
        <td><textarea aria-label=${`Expected ${i + 1}`} rows="2" value=${s.expected}
          onInput=${(e) => put(i, "expected", e.target.value)}></textarea>
          ${s.citation ? html`<div class="muted small">cited</div>` : null}</td>
        <td><select aria-label=${`Basis ${i + 1}`} value=${s.basis || "rule"}
          onChange=${(e) => put(i, "basis", e.target.value)}>
          <option value="rule">rule</option><option value="observed">observed</option>
          ${s.basis === "imported" ? html`<option value="imported">from the tool</option>` : null}</select></td>
        <td class="nowrap">
          <button type="button" class="btn small" aria-label=${`Move step ${i + 1} up`} disabled=${i === 0}
            onClick=${() => move(i, -1)}>↑</button>
          <button type="button" class="btn small" aria-label=${`Move step ${i + 1} down`}
            disabled=${i === steps.length - 1} onClick=${() => move(i, 1)}>↓</button>
          <button type="button" class="btn small" aria-label=${`Remove step ${i + 1}`} disabled=${steps.length === 1}
            onClick=${() => setSteps((all) => all.filter((_, j) => j !== i))}>✕</button></td>
      </tr>`)}</tbody>
    </table>
    <button type="button" class="btn small"
      onClick=${() => setSteps((all) => [...all, { action: "", expected: "", basis: "rule", citation: null }])}>
      + Add step</button>
    <p class="muted small">Every edit is a new version; v${test.version} stays as it is. Save approves the new version as
      yours.</p>
    <div class="dialog-buttons">
      <button type="button" class="btn" onClick=${() => close(null)}>Cancel</button>
      <button type="button" class="btn" disabled=${!ok} onClick=${() => done(true)}>Save as draft</button>
      <button type="submit" class="btn primary" disabled=${!ok}>Save</button>
    </div>
  </form>`;
}

export function observedSteps(test) {
  return test.steps.map((s, i) => (s.basis === "observed" ? i + 1 : 0)).filter(Boolean);
}

export function listWords(nums) {
  return nums.length === 1 ? `Step ${nums[0]}` : `Steps ${nums.slice(0, -1).join(", ")} and ${nums[nums.length - 1]}`;
}

// Where a test lives in the test-management tool: imported from it or published to it, and what the tool said at the
// last sync (its status and folder). A link made before syncing existed has no sync facts yet.
function TmLinkLine({ link: l }) {
  const facts = [l.tool_status ? `status ${l.tool_status}` : null, l.tool_folder ? `folder ${l.tool_folder}` : null,
                 l.published_version ? `published v${l.published_version}` : null,
                 l.synced_at ? `last synced ${when(l.synced_at)}` : "not synced yet"].filter(Boolean);
  return html`<div class="muted line">${l.origin === "imported" ? "Imported from the tool:" : "Published to the tool:"} <${TmLink} link=${l} />
    · ${facts.join(" · ")}</div>`;
}

export function TestDetailPage({ project, testKey }) {
  const { environments } = useProject();
  const state = useFetch(`/api/tests/${enc(testKey)}`);
  const execs = useFetch(`/api/tests/${enc(testKey)}/executions`);
  const trials = useFetch(`/api/tests/${enc(testKey)}/trial-runs`);
  const bugsOf = useFetch(`/api/p/${enc(project)}/bugs?test=${enc(testKey)}`);
  const refs = useRefs("test", state.data && state.data.test_id);
  const sets = useFetch(`/api/p/${enc(project)}/sets`);
  const plans = useFetch(`/api/p/${enc(project)}/plans`);
  const [tab, setTab] = useState("steps");
  const [busy, setBusy] = useState(false);
  const d = state.data;
  // An old key (merged away) answers {redirect: new_key}; follow it to the test's page, in whichever project it lives.
  const moving = useAliasRedirect(d, "tests");
  if (!d || moving) return html`<${Loading} state=${state} />`;
  const t = d.test;
  const marks = d.marks || {};
  const executions = execs.data ? execs.data.executions : [];
  const trialRuns = trials.data ? trials.data.runs : [];
  const bugs = bugsOf.data ? bugsOf.data.bugs.filter((b) => b.status !== "dismissed") : [];
  const latest = d.versions.length ? d.versions[d.versions.length - 1].version : t.version;
  // One action at a time: the buttons stay disabled until the dialog closes and the request answers.
  const guard = (fn) => async () => {
    if (busy) return;
    setBusy(true);
    try {
      await attempt(fn);
    } finally {
      setBusy(false);
    }
  };

  const approve = guard(async () => {
    const observed = observedSteps(t);
    if (observed.length) {
      const ok = await confirmDialog({
        title: `Approve v${t.version}`, okLabel: "Approve anyway",
        message: `${listWords(observed)} only ${observed.length === 1 ? "describes" : "describe"} what the app does today. Approve anyway?`,
      });
      if (!ok) return;
    }
    await post(`/api/tests/${enc(testKey)}/approve`, { version: t.version, accept_observed: observed.length > 0 });
    notify(`${testKey} v${t.version} approved`);
  });
  const edit = guard(async () => {
    const v = await openDialog(EditTestBody, { test: { ...t, key: testKey } }, { wide: true });
    if (!v) return;
    const observed = observedSteps(v);
    if (observed.length && !v.draft) {
      const ok = await confirmDialog({
        title: `Save and approve ${testKey}`, okLabel: "Save anyway",
        message: `${listWords(observed)} only ${observed.length === 1 ? "describes" : "describe"} what the app does today. Approve anyway?`,
      });
      if (!ok) return;
    }
    const r = await post(`/api/tests/${enc(testKey)}/edit`, { base_version: t.version, ...v,
                                                              accept_observed: observed.length > 0 && !v.draft });
    notify(v.draft ? `${testKey} v${r.test.version} saved as a draft` : `${testKey} v${r.test.version} saved and approved`);
  });
  const addTo = (kind) => guard(async () => {
    const target = await pickCollection(project, kind);
    if (!target) return;
    await post(`/api/p/${enc(project)}/bulk`, { action: kind === "set" ? "add_to_set" : "add_to_plan", target,
                                                selection: { keys: [testKey] } });
    notify(`${testKey} added to ${target}`);
  });
  const mark = async (body, done) => {
    await post(`/api/tests/${enc(testKey)}/mark`, body);
    notify(done);
  };
  const obsolete = guard(async () => {
    const ok = await confirmDialog({ title: `Mark ${testKey} obsolete`, okLabel: "Mark obsolete",
                                     message: "It stays in history but is never run. Restore brings it back." });
    if (ok) await mark({ mark: "obsolete" }, `${testKey} marked obsolete`);
  });
  const needsChange = guard(async () => {
    const note = await needsChangeNote(1);
    if (note) await mark({ mark: "needs_change", note }, `${testKey} marked needs change`);
  });

  // Areas: organising only, so a change is instant (no new version, no approval).
  const areas = d.areas || [];
  const addArea = guard(async () => {
    const a = await pickArea(project, { title: `Add ${testKey} to an area`, okLabel: "Add",
                                        exclude: areas.map((x) => x.key) });
    if (!a) return;
    await post(`/api/tests/${enc(testKey)}/areas`, { add: [a.key] });
    notify(`${testKey} added to ${a.name}`);
  });
  const removeArea = (a) => guard(async () => {
    await post(`/api/tests/${enc(testKey)}/areas`, { remove: [a.key] });
    notify(`${testKey} removed from ${a.name || a.key}`);
  });
  const area = areas.length ? (areas[0].name || areas[0].key) : null;
  const named = (keys, list) => (keys.length
    ? keys.map((k) => ((list || []).find((x) => x.key === k) || { name: k }).name).join(", ") : "—");
  const tabs = [
    ["steps", "Steps"],
    ["changes", d.versions.length > 1 ? `Changes v${latest - 1} → v${latest}` : "Changes"],
    ["executions", `Executions ${executions.length}`],
    ["trials", `Trial runs ${trialRuns.length}`],
    ["bugs", `Bugs ${bugs.length}`],
    ["knowledge", `Knowledge ${d.knowledge.length}`],
  ];
  return html`<div class=${marks.obsolete ? "detail obsolete" : "detail"}>
    <div class="muted crumbs"><a href=${`#/p/${enc(project)}/tests`}>Tests</a>${area ? ` › ${area}` : ""} › ${testKey}</div>
    <div class="headline">
      <h1>${t.title}</h1>
      <${VersionHeader} test=${t} versions=${d.versions} />
    </div>
    <div class="row muted"><${Origin} project=${project} test=${t} /></div>
    <div class="actions">
      ${t.status !== "retired" ? html`<button type="button" class="btn" disabled=${busy} onClick=${edit}>Edit…</button>`
        : null}
      ${t.status === "draft" ? html`<button type="button" class="btn primary" disabled=${busy} onClick=${approve}>
        Approve v${t.version}</button>` : null}
      <button type="button" class="btn" disabled=${busy} onClick=${addTo("set")}>Add to set ▾</button>
      <button type="button" class="btn" disabled=${busy} onClick=${addTo("plan")}>Add to plan ▾</button>
      ${marks.obsolete
        ? html`<button type="button" class="btn" disabled=${busy}
            onClick=${guard(() => mark({ mark: "restore" }, `${testKey} restored`))}>Restore</button>`
        : html`<button type="button" class="btn" disabled=${busy} onClick=${obsolete}>Mark obsolete</button>`}
      <button type="button" class="btn" disabled=${busy} onClick=${needsChange}>Mark needs change…</button>
      ${marks.needs_change ? html`<button type="button" class="btn" disabled=${busy}
          onClick=${guard(() => mark({ mark: "clear_needs_change" }, `${testKey}: needs change cleared`))}>
          Clear needs change</button>` : null}
      <button type="button" class="btn" disabled=${busy}
        onClick=${guard(() => copyRunCommand(`tests ${testKey}`, environments))}>Copy run command</button>
    </div>
    <div class="line areas-line">${"Areas: "}
      ${areas.map((a) => html`<span class=${"pill link" + (a.status === "retired" ? " grey" : "")} key=${a.key}
          title=${a.status === "confirmed" ? a.key : `${a.key} · ${a.status}`}>${a.name || a.key}
          <button type="button" class="x" aria-label=${`Remove from ${a.name || a.key}`}
            title=${`Remove from ${a.name || a.key}`} disabled=${busy} onClick=${removeArea(a)}>×</button></span> `)}
      ${areas.length ? null : html`<span class="muted">none </span>`}
      <button type="button" class="btn small" disabled=${busy} onClick=${addArea}>+ Area</button>
      <span class="muted small"> Changing areas is instant: no new version, no approval.</span>
    </div>
    ${(d.area_changes || []).length ? html`<details class="muted small line area-changes">
      <summary>Area changes (${d.area_changes.length})</summary>
      <ul>${d.area_changes.map((c, i) => html`<li key=${i}>
        ${`${when(c.at)} · ${c.by} ${c.action} ${c.area_name || c.area}`}</li>`)}</ul></details>` : null}
    <div class="muted line">
      Sets: ${named(d.sets, sets.data && sets.data.sets)} ·
      Plans: ${named(d.plans, plans.data && plans.data.plans)} · Story: ${t.story_ref || "—"}
    </div>
    ${(d.tm_links || []).map((l) => html`<${TmLinkLine} key=${l.tool + l.tool_key} link=${l} />`)}
    ${marks.obsolete || marks.needs_change ? html`<div class="marks-line"><${Marks} marks=${marks} />
      ${marks.needs_change ? html` <span class="muted">· marked by ${marks.needs_change.by || "someone"}
        ${when(marks.needs_change.at)}</span>` : null}</div>` : null}
    <${PairMarkBadges} project=${project} kind="test" marks=${t.open_marks} />
    <div class="tabbar" role="tablist">
      ${tabs.map(([id, label]) => html`<button type="button" role="tab" key=${id} aria-selected=${tab === id}
          class=${"btn" + (tab === id ? " on" : "")} onClick=${() => setTab(id)}>${label}</button>`)}
    </div>
    ${tab === "steps" ? html`<${StepsTab} test=${t} />` : null}
    ${tab === "changes" ? html`<${ChangesTab} testKey=${testKey} versions=${d.versions} latest=${latest} />` : null}
    ${tab === "executions" ? html`<${ExecutionsTab} project=${project} executions=${executions} />` : null}
    ${tab === "trials" ? (trialRuns.length
      ? html`<${TrialRunList} project=${project} runs=${trialRuns} showTest=${false} />`
      : html`<p class="muted">No trial runs of this test.</p>`) : null}
    ${tab === "bugs" ? (bugs.length ? html`<${BugTable} project=${project} bugs=${bugs} />`
      : html`<p class="muted">No bugs found by this test.</p>`) : null}
    ${tab === "knowledge" ? html`<${KnowledgeTab} knowledge=${d.knowledge} />` : null}
    <${EvidenceBlock} project=${project} refs=${refs.data && refs.data.from} />
  </div>`;
}
