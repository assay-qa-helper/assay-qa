// The page's entry: a hash router over the shell. Routes: #/ home, #/p/KEY/tests[/T], #/p/KEY/areas[/A],
// #/p/KEY/knowledge[/ITEM | /in/AREA | /from-sessions], #/p/KEY/marks/MARK, #/p/KEY/sets[/S], #/p/KEY/plans[/P], #/p/KEY/executions[/E | /trial/R] and
// #/p/KEY/bugs[/B], #/p/KEY/anomalies/N, #/p/KEY/sessions[/W], #/p/KEY/artifacts/D, #/p/KEY/sources/ID, #/p/KEY/approvals and #/runs/ID[/step/N] (the run page, which opens in a tab of its own).
import { render, useEffect, useState } from "./vendor/htm-preact-standalone.mjs";
import { html, Shell } from "./components.mjs";
import { HomePage, TestsPage, TestDetailPage } from "./pages-tests.mjs";
import { AreasPage } from "./pages-areas.mjs";
import { SetsPage, SetDetailPage } from "./pages-sets.mjs";
import { PlansPage, PlanDetailPage } from "./pages-plans.mjs";
import { ExecutionsPage, ExecutionDetailPage, TrialRoundPage } from "./pages-executions.mjs";
import { ApprovalsPage } from "./pages-approvals.mjs";
import { KnowledgePage, MarkPage } from "./pages-knowledge.mjs";
import { BugsPage } from "./pages-bugs.mjs";
import { AnomalyPage } from "./pages-anomalies.mjs";
import { RunPage } from "./pages-run.mjs";
import { SessionsPage, SessionPage } from "./pages-sessions.mjs";
import { ArtifactPage, SourcePage } from "./pages-artifacts.mjs";

const KEY = "([A-Za-z0-9][A-Za-z0-9_-]*)";

function NotFound() {
  return html`<p class="muted">There is no such page. <a href="#/">All projects</a></p>`;
}

// [pattern, render(match groups)]. Each project route renders inside the Shell with its tab.
const ROUTES = [
  [/^\/?$/, () => html`<${Shell} project=${null}><${HomePage} /><//>`],
  [new RegExp(`^/p/${KEY}/tests$`), (p) => html`<${Shell} project=${p} tab="tests"><${TestsPage} key=${p} project=${p} /><//>`],
  [new RegExp(`^/p/${KEY}/tests/${KEY}$`),
   (p, t) => html`<${Shell} project=${p} tab="tests"><${TestDetailPage} key=${t} project=${p} testKey=${t} /><//>`],
  // One AreasPage per project (its tree keeps "Show retired" and what is folded while another area is chosen).
  // "none" is the tests in no area.
  [new RegExp(`^/p/${KEY}/areas$`), (p) => html`<${Shell} project=${p} tab="areas"><${AreasPage} key=${p} project=${p} /><//>`],
  [new RegExp(`^/p/${KEY}/areas/${KEY}$`),
   (p, a) => html`<${Shell} project=${p} tab="areas"><${AreasPage} key=${p} project=${p} areaKey=${a} /><//>`],
  [new RegExp(`^/p/${KEY}/knowledge$`),
   (p) => html`<${Shell} project=${p} tab="knowledge"><${KnowledgePage} key=${p} project=${p} /><//>`],
  // The list filtered to one area ("none": the items in no area); before the item route, which would take "in".
  [new RegExp(`^/p/${KEY}/knowledge/in/${KEY}$`),
   (p, a) => html`<${Shell} project=${p} tab="knowledge"><${KnowledgePage} key=${p + "/" + a} project=${p} area=${a} /><//>`],
  [new RegExp(`^/p/${KEY}/knowledge/from-sessions$`),
   (p) => html`<${Shell} project=${p} tab="knowledge"><${KnowledgePage} key=${p + "/from-sessions"} project=${p} view="sessions" /><//>`],
  [new RegExp(`^/p/${KEY}/knowledge/${KEY}$`),
   (p, i) => html`<${Shell} project=${p} tab="knowledge"><${KnowledgePage} key=${i} project=${p} itemId=${i} /><//>`],
  [new RegExp(`^/p/${KEY}/marks/${KEY}$`),
   (p, m) => html`<${Shell} project=${p} tab="knowledge"><${MarkPage} key=${m} project=${p} markId=${m} /><//>`],
  [new RegExp(`^/p/${KEY}/sets$`), (p) => html`<${Shell} project=${p} tab="sets"><${SetsPage} key=${p} project=${p} /><//>`],
  [new RegExp(`^/p/${KEY}/sets/${KEY}$`),
   (p, s) => html`<${Shell} project=${p} tab="sets"><${SetDetailPage} key=${s} project=${p} setKey=${s} /><//>`],
  [new RegExp(`^/p/${KEY}/plans$`), (p) => html`<${Shell} project=${p} tab="plans"><${PlansPage} key=${p} project=${p} /><//>`],
  [new RegExp(`^/p/${KEY}/plans/${KEY}$`),
   (p, x) => html`<${Shell} project=${p} tab="plans"><${PlanDetailPage} key=${x} project=${p} planKey=${x} /><//>`],
  [new RegExp(`^/p/${KEY}/executions$`),
   (p) => html`<${Shell} project=${p} tab="executions"><${ExecutionsPage} key=${p} project=${p} /><//>`],
  [new RegExp(`^/p/${KEY}/executions/trial/${KEY}$`),
   (p, r) => html`<${Shell} project=${p} tab="executions"><${TrialRoundPage} key=${r} project=${p} roundId=${r} /><//>`],
  [new RegExp(`^/p/${KEY}/executions/${KEY}$`),
   (p, e) => html`<${Shell} project=${p} tab="executions"><${ExecutionDetailPage} key=${e} project=${p} execKey=${e} /><//>`],
  [new RegExp(`^/p/${KEY}/bugs$`), (p) => html`<${Shell} project=${p} tab="bugs"><${BugsPage} key=${p} project=${p} /><//>`],
  [new RegExp(`^/p/${KEY}/bugs/${KEY}$`),
   (p, b) => html`<${Shell} project=${p} tab="bugs"><${BugsPage} key=${b} project=${p} bugKey=${b} /><//>`],
  [new RegExp(`^/p/${KEY}/anomalies/${KEY}$`),
   (p, n) => html`<${Shell} project=${p} tab="areas"><${AnomalyPage} key=${n} project=${p} anomalyKey=${n} /><//>`],
  [new RegExp(`^/p/${KEY}/sessions$`),
   (p) => html`<${Shell} project=${p} tab="sessions"><${SessionsPage} key=${p} project=${p} /><//>`],
  [new RegExp(`^/p/${KEY}/sessions/${KEY}$`),
   (p, s) => html`<${Shell} project=${p} tab="sessions"><${SessionPage} key=${s} project=${p} sessionKey=${s} /><//>`],
  [new RegExp(`^/p/${KEY}/artifacts/${KEY}$`),
   (p, a) => html`<${Shell} project=${p} tab="sessions"><${ArtifactPage} key=${a} project=${p} artifactKey=${a} /><//>`],
  [new RegExp(`^/p/${KEY}/sources/${KEY}$`),
   (p, i) => html`<${Shell} project=${p} tab="sessions"><${SourcePage} key=${i} project=${p} sourceId=${i} /><//>`],
  // The run page brings its own Shell: its project is only known once the run has loaded.
  [new RegExp(`^/runs/${KEY}$`), (r) => html`<${RunPage} key=${r} runId=${r} />`],
  [new RegExp(`^/runs/${KEY}/step/(\\d+)$`), (r, n) => html`<${RunPage} key=${r} runId=${r} step=${n} />`],
  [new RegExp(`^/p/${KEY}/approvals$`),
   (p) => html`<${Shell} project=${p} tab="approvals"><${ApprovalsPage} key=${p} project=${p} /><//>`],
];

function currentPath() {
  const raw = location.hash.replace(/^#/, "") || "/";
  try {
    return decodeURIComponent(raw);
  } catch (e) {
    return raw;
  }
}

function App() {
  const [path, setPath] = useState(currentPath());
  useEffect(() => {
    const on = () => { setPath(currentPath()); window.scrollTo(0, 0); };
    window.addEventListener("hashchange", on);
    return () => window.removeEventListener("hashchange", on);
  }, []);
  for (const [rx, view] of ROUTES) {
    const m = rx.exec(path);
    if (m) return view(...m.slice(1));
  }
  return html`<${Shell} project=${null}><${NotFound} /><//>`;
}

// index.html shows "Loading…" until this module runs; render would keep it below the page, so it goes first.
const root = document.getElementById("app");
while (root.firstChild) root.removeChild(root.firstChild);
render(html`<${App} />`, root);
