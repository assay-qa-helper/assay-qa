// The page's entry: a hash router over the shell. Routes: #/ home, #/p/KEY/tests, #/p/KEY/tests/T;
// sets, plans, executions and approvals come next (Task 6) and show a placeholder until then.
import { render, useEffect, useState } from "./vendor/htm-preact-standalone.mjs";
import { html, Shell } from "./components.mjs";
import { HomePage, TestsPage, TestDetailPage } from "./pages-tests.mjs";

const KEY = "([A-Za-z0-9][A-Za-z0-9_-]*)";

function Pending({ tab }) {
  return html`<p class="muted">The ${tab} page is not built yet.</p>`;
}

function NotFound() {
  return html`<p class="muted">There is no such page. <a href="#/">All projects</a></p>`;
}

// [pattern, render(match groups)]. Each project route renders inside the Shell with its tab.
const ROUTES = [
  [/^\/?$/, () => html`<${Shell} project=${null}><${HomePage} /><//>`],
  [new RegExp(`^/p/${KEY}/tests$`), (p) => html`<${Shell} project=${p} tab="tests"><${TestsPage} key=${p} project=${p} /><//>`],
  [new RegExp(`^/p/${KEY}/tests/${KEY}$`),
   (p, t) => html`<${Shell} project=${p} tab="tests"><${TestDetailPage} key=${t} project=${p} testKey=${t} /><//>`],
  [new RegExp(`^/p/${KEY}/(sets|plans|executions|approvals)(?:/${KEY})?$`),
   (p, tab) => html`<${Shell} project=${p} tab=${tab}><${Pending} tab=${tab} /><//>`],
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

render(html`<${App} />`, document.getElementById("app"));
