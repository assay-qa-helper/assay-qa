// Approvals: one inbox of draft test versions, proposed knowledge and open questions. Each approval records the user
// and the note "via: ui". Execution approvals stay in the chat, where the run starts.
import { useState } from "./vendor/htm-preact-standalone.mjs";
import { get, post } from "./api.mjs";
import {
  html, enc, when, useFetch, useGuard, Loading, notify, confirmDialog, textDialog,
} from "./components.mjs";
import { observedSteps, listWords } from "./pages-tests.mjs";

const KINDS = [["all", "All"], ["tests", "Tests"], ["knowledge", "Knowledge"], ["questions", "Questions"]];

export function ApprovalsPage({ project }) {
  const state = useFetch(`/api/p/${enc(project)}/approvals`);
  const [kind, setKind] = useState("all");
  const [busy, guard] = useGuard();
  const d = state.data;
  if (!d) return html`<${Loading} state=${state} />`;
  const counts = { tests: d.tests.length, knowledge: d.knowledge.length, questions: d.questions.length };
  counts.all = counts.tests + counts.knowledge + counts.questions;
  const show = (k) => kind === "all" || kind === k;

  const approve = (t) => guard(async () => {
    const v = await get(`/api/tests/${enc(t.key)}/versions/${t.version}`);
    const observed = observedSteps(v.test);
    if (observed.length) {
      const ok = await confirmDialog({
        title: `Approve ${t.key} v${t.version}`, okLabel: "Approve anyway",
        message: `${listWords(observed)} only ${observed.length === 1 ? "describes" : "describe"} what the app does today. Approve anyway?`,
      });
      if (!ok) return;
    }
    await post(`/api/tests/${enc(t.key)}/approve`, { version: t.version, accept_observed: observed.length > 0 });
    notify(`${t.key} v${t.version} approved`);
  });
  const revise = (k, verb) => guard(async () => {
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
  const answer = (q) => guard(async () => {
    const text = await textDialog({ title: "Answer the question", label: q.text, okLabel: "Save answer",
                                    multiline: true });
    if (!text) return;
    await post(`/api/questions/${enc(q.id)}/answer`, { resolution: text });
    notify("Answer saved");
  });

  return html`<div>
    <div class="headline"><h1>Approvals</h1><span class="muted">everything waiting for you in ${project}</span></div>
    <div class="seg" role="group" aria-label="Show">
      ${KINDS.map(([id, label]) => html`<button type="button" key=${id} aria-pressed=${kind === id}
          class=${"btn small" + (kind === id ? " on" : "")} onClick=${() => setKind(id)}>${label} ${counts[id]}</button>`)}
    </div>
    <table class="tbl approvals"><tbody>
      ${show("tests") ? d.tests.map((t) => html`<tr key=${"t" + t.key}>
        <td><span class="pill">test</span></td>
        <td><a href=${`#/p/${enc(project)}/tests/${enc(t.key)}`}><b>${t.key}</b></a> v${t.version} ${t.title}
          <div class="muted small">by ${t.author} · ${when(t.created_at)}${t.story_ref ? ` · story ${t.story_ref}` : ""}</div></td>
        <td class="buttons">
          <a href=${`#/p/${enc(project)}/tests/${enc(t.key)}`}>Review</a>
          <button type="button" class="btn primary" disabled=${busy} onClick=${approve(t)}>Approve</button></td>
      </tr>`) : null}
      ${show("knowledge") ? d.knowledge.map((k) => html`<tr key=${"k" + k.id}>
        <td><span class="pill">knowledge</span></td>
        <td><b>${k.title}</b> <span class="muted small">${k.type.replace("_", " ")} v${k.version}${k.area ? ` · ${k.area}` : ""}</span>
          <div class="body">${k.body}</div>
          <div class="muted small">by ${k.author} · ${when(k.created_at)}</div></td>
        <td class="buttons">
          <button type="button" class="btn" disabled=${busy} onClick=${revise(k, "dispute")}>Dispute</button>
          <button type="button" class="btn primary" disabled=${busy} onClick=${revise(k, "confirm")}>Confirm</button></td>
      </tr>`) : null}
      ${show("questions") ? d.questions.map((q) => html`<tr key=${"q" + q.id}>
        <td><span class="pill">question</span></td>
        <td>${q.text}<div class="muted small">by ${q.author} · ${when(q.created_at)}</div></td>
        <td class="buttons"><button type="button" class="btn primary" disabled=${busy} onClick=${answer(q)}>Answer…</button></td>
      </tr>`) : null}
    </tbody></table>
    ${!counts[kind] ? html`<p class="muted">Nothing waiting for you${kind === "all" ? "" : ` in ${kind}`}.</p>` : null}
    <p class="muted small">Execution approvals stay in the chat: the run starts there.</p>
  </div>`;
}
