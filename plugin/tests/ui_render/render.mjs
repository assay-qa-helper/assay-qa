// Renders the UI page in node with a minimal fake DOM and canned API answers (no network, no browser), then
// prints the visible text of each route and the results of a few clicks as JSON.
// Usage: node render.mjs <static dir> <fixtures.json>
// fixtures.json: {"responses": {"GET /api/...": {...}}, "steps": [{"hash": "#/...", "click": ["button text", ...]}]}
import { readFileSync } from "node:fs";
import { pathToFileURL } from "node:url";

const [staticDir, fixturesPath] = process.argv.slice(2);
const fixtures = JSON.parse(readFileSync(fixturesPath, "utf8"));

const scrolled = [];  // the ids of the elements scrolled into view
const downloads = [];  // anchors a script clicked: {href, download}

class Node {
  constructor(nodeType, name) {
    this.nodeType = nodeType;
    this.nodeName = name;
    this.localName = name && name.toLowerCase();
    this.childNodes = [];
    this.parentNode = null;
    this.listeners = {};
    this.attributes = {};
    this.style = { setProperty: (k, v) => { this.style[k] = v; } };
  }
  get firstChild() { return this.childNodes[0] || null; }
  get nextSibling() {
    if (!this.parentNode) return null;
    const s = this.parentNode.childNodes;
    return s[s.indexOf(this) + 1] || null;
  }
  appendChild(c) { return this.insertBefore(c, null); }
  insertBefore(c, ref) {
    if (c.parentNode) c.parentNode.removeChild(c);
    const i = ref ? this.childNodes.indexOf(ref) : -1;
    if (i < 0) this.childNodes.push(c); else this.childNodes.splice(i, 0, c);
    c.parentNode = this;
    return c;
  }
  removeChild(c) {
    const i = this.childNodes.indexOf(c);
    if (i >= 0) this.childNodes.splice(i, 1);
    c.parentNode = null;
    return c;
  }
  remove() { if (this.parentNode) this.parentNode.removeChild(this); }
  setAttribute(k, v) { this.attributes[k] = String(v); }
  removeAttribute(k) { delete this.attributes[k]; }
  getAttribute(k) { return k in this.attributes ? this.attributes[k] : null; }
  addEventListener(t, fn) { (this.listeners[t] = this.listeners[t] || []).push(fn); }
  removeEventListener(t, fn) { this.listeners[t] = (this.listeners[t] || []).filter((f) => f !== fn); }
  contains(n) { for (let x = n; x; x = x.parentNode) if (x === this) return true; return false; }
  querySelector() { return null; }
  focus() {}
  click() {  // a script clicking an anchor (a download): recorded, never followed
    if (this.localName === "a") downloads.push({ href: this.attributes.href, download: "download" in this.attributes ? this.attributes.download : null });
  }
  scrollIntoView() { scrolled.push(this.attributes.id || this.nodeName); }
  select() {}
  get textContent() {
    if (this.nodeType === 3) return this.data;
    if (this.localName === "input" && this.attributes.type !== "checkbox" && this.attributes.type !== "radio") {
      const v = this.value !== undefined ? this.value : this.attributes.value;
      return v ? `[${v}]` : "";
    }
    return this.childNodes.map((c) => c.textContent).join("");
  }
  set textContent(v) { this.childNodes = []; if (v) this.appendChild(doc.createTextNode(v)); }
}

// Preact lowercases an event name only when the element has the on<name> property, as real elements do.
for (const ev of ["click", "change", "input", "submit", "focus", "keydown", "touchstart", "touchend"]) Node.prototype["on" + ev] = null;

const doc = {
  createElement: (t) => new Node(1, t.toUpperCase()),
  createElementNS: (ns, t) => new Node(1, t.toUpperCase()),
  createTextNode: (d) => { const n = new Node(3, "#text"); n.data = String(d); return n; },
  listeners: {},
  addEventListener(t, fn) { (doc.listeners[t] = doc.listeners[t] || []).push(fn); },
  removeEventListener(t, fn) { doc.listeners[t] = (doc.listeners[t] || []).filter((f) => f !== fn); },
  execCommand: () => true,
};
doc.body = doc.createElement("body");
const app = doc.createElement("div");
doc.body.appendChild(app);
doc.getElementById = (id) => (id === "app" ? app : null);

const winListeners = {};
const loc = { hash: "#/", pathname: "/", search: "" };
Object.defineProperty(loc, "replace", { value: (h) => { loc.hash = h.startsWith("#") ? h : "#" + h; fire("hashchange"); } });
function fire(type) { for (const fn of winListeners[type] || []) fn({ type }); }

globalThis.document = doc;
globalThis.window = globalThis;
globalThis.location = loc;
globalThis.addEventListener = (t, fn) => { (winListeners[t] = winListeners[t] || []).push(fn); };
globalThis.removeEventListener = (t, fn) => { winListeners[t] = (winListeners[t] || []).filter((f) => f !== fn); };
globalThis.scrollTo = () => {};
globalThis.requestAnimationFrame = (cb) => setTimeout(cb, 0);  // hooks run effects after a frame
globalThis.cancelAnimationFrame = (id) => clearTimeout(id);
Object.defineProperty(globalThis, "navigator", { value: { clipboard: { writeText: async () => {} } } });

const store = new Map(Object.entries(fixtures.storage || {}));  // localStorage, kept for the whole run
const boom = () => { throw new Error("storage is blocked"); };  // fixtures.storage_throws: a private window or blocked site data
globalThis.localStorage = fixtures.storage_throws ? { getItem: boom, setItem: boom, removeItem: boom } : { getItem: (k) => (store.has(k) ? store.get(k) : null), setItem: (k, v) => { store.set(k, String(v)); },
                            removeItem: (k) => { store.delete(k); } };

const calls = [];
const posts = [];
globalThis.fetch = async (path, init = {}) => {
  const method = init.method || "GET";
  calls.push(`${method} ${path}`);
  if (method === "POST") posts.push({ path, body: JSON.parse(init.body), headers: init.headers });
  const key = `${method} ${path}`;
  let hit = fixtures.responses[key] || fixtures.responses[`${method} ${path.split("?")[0]}`];
  // {"__before": X, "__after": Y}: X until the page has made a write, Y after it (what a refetch shows once a decision is saved)
  if (hit && typeof hit === "object" && hit.__after !== undefined) hit = posts.length ? hit.__after : hit.__before;
  let status = hit ? 200 : 404;
  if (hit && typeof hit === "object" && hit.__status) { status = hit.__status; hit = hit.body; }  // a canned failure
  const body = hit || { ok: false, error: { code: "not_found", message: `no fixture for ${key}` } };
  return { status, ok: status === 200, json: async () => (typeof body === "string" ? JSON.parse(body) : body),
           text: async () => (typeof body === "string" ? body : JSON.stringify(body)) };
};

const settle = () => new Promise((r) => setTimeout(r, 60));

function find(node, pred) {
  if (pred(node)) return node;
  for (const c of node.childNodes) { const f = find(c, pred); if (f) return f; }
  return null;
}

function click(text) {
  const label = (n) => n.textContent.replace(/\s+/g, " ").trim();
  const isButton = (n) => n.localName === "button";
  const btn = find(doc.body, (n) => isButton(n) && label(n) === text)
    || find(doc.body, (n) => isButton(n) && label(n).startsWith(text));
  if (!btn) throw new Error(`no button "${text}" in: ${visible()}`);
  if (btn.attributes.type === "submit" && btn.disabled !== true && btn.attributes.disabled === undefined) {
    let form = btn.parentNode;
    while (form && form.localName !== "form") form = form.parentNode;
    for (const fn of (form && form.listeners.submit) || []) {
      fn.call(form, { type: "submit", target: form, currentTarget: form, preventDefault() {} });
    }
  }
  for (const fn of btn.listeners.click || []) {
    fn.call(btn, { type: "click", target: btn, currentTarget: btn, preventDefault() {}, stopPropagation() {} });
  }
}

function fireValue(el, type, value) {
  if (!el) throw new Error(`no field for ${type} in: ${visible()}`);
  el.value = value;
  for (const fn of el.listeners[type] || []) fn.call(el, { type, target: el, currentTarget: el, preventDefault() {} });
}

function disabledButtons() {
  const out = [];
  const walk = (n) => {
    if (n.localName === "button" && (n.disabled === true || ("disabled" in n.attributes && n.attributes.disabled !== "false"))) {
      out.push(n.textContent.replace(/\s+/g, " ").trim());
    }
    n.childNodes.forEach(walk);
  };
  walk(doc.body);
  return out;
}

function anchors() {
  const out = [];
  const walk = (n) => {
    if (n.localName === "a") {
      out.push({ href: n.attributes.href, target: n.attributes.target, rel: n.attributes.rel, class: n.attributes.class,
                 text: n.textContent.replace(/\s+/g, " ").trim() });
    }
    n.childNodes.forEach(walk);
  };
  walk(doc.body);
  return out;
}

function buttonLabels() {
  const out = [];
  const walk = (n) => {
    if (n.localName === "button") out.push(n.textContent.replace(/\s+/g, " ").trim());
    n.childNodes.forEach(walk);
  };
  walk(doc.body);
  return out;
}

function imageSources() {
  const out = [];
  const walk = (n) => {
    if (n.localName === "img") out.push(n.attributes.src);
    n.childNodes.forEach(walk);
  };
  walk(doc.body);
  return out;
}

function tagCounts() {  // how many elements of each tag the page has (what was rendered as elements, not as text)
  const out = {};
  const walk = (n) => {
    if (n.nodeType === 1) out[n.localName] = (out[n.localName] || 0) + 1;
    n.childNodes.forEach(walk);
  };
  walk(doc.body);
  return out;
}

function classesOf(token) {
  const out = [];
  const walk = (n) => {
    const c = n.attributes && n.attributes.class;
    if (c && c.split(/\s+/).includes(token)) out.push(c);
    n.childNodes.forEach(walk);
  };
  walk(doc.body);
  return out;
}

const visible = () => doc.body.textContent.replace(/\s+/g, " ").trim();

if (fixtures.steps.length && fixtures.steps[0].hash !== undefined) loc.hash = fixtures.steps[0].hash;
await import(pathToFileURL(`${staticDir}/app.mjs`).href);
const out = [];
for (const step of fixtures.steps) {
  if (step.hash !== undefined) { loc.hash = step.hash; fire("hashchange"); }
  await settle();
  await settle();
  if (step.wait) await new Promise((r) => setTimeout(r, step.wait));
  const text = visible();
  const clicked = [];
  for (const c of step.click || []) {
    try {
      click(c);
      await settle();
      clicked.push(visible());
    } catch (e) {
      clicked.push(`CLICK FAILED: ${e.message}`);
    }
  }
  // actions: [{"type": [aria-label, text]}, {"choose": [label text, value]}, {"check": checkbox aria-label},
  //           {"click": text}, {"wait": ms}, {"key": "ArrowRight"} (a keydown on the document),
  //           {"swipe": dx} (a touch move of dx px on the dialog)],
  // run without settling between them (so a debounce can still be pending), each result recorded.
  const acted = [];
  const dots = [];  // after each action, the class attribute of every element with the class "dot"
  for (const a of step.actions || []) {
    try {
      if (a.wait) await new Promise((r) => setTimeout(r, a.wait));
      if (a.click) click(a.click);
      if (a.key) {
        for (const fn of [...(doc.listeners.keydown || [])]) fn({ type: "keydown", key: a.key, preventDefault() {} });
        await settle();
      }
      if (a.swipe !== undefined) {
        const dlg = find(doc.body, (n) => n.attributes.role === "dialog");
        if (!dlg) throw new Error(`no dialog in: ${visible()}`);
        const touch = (x) => ({ touches: [{ clientX: x }], changedTouches: [{ clientX: x }] });
        for (const fn of dlg.listeners.touchstart || []) fn.call(dlg, { type: "touchstart", ...touch(200) });
        for (const fn of dlg.listeners.touchend || []) fn.call(dlg, { type: "touchend", ...touch(200 + a.swipe) });
        await settle();
      }
      if (a.type) fireValue(find(doc.body, (n) => (n.localName === "input" || n.localName === "textarea")
                                             && n.attributes["aria-label"] === a.type[0]),
                            "input", a.type[1]);
      if (a.check) {
        const box = find(doc.body, (n) => n.localName === "input" && n.attributes["aria-label"] === a.check);
        if (!box) throw new Error(`no checkbox "${a.check}" in: ${visible()}`);
        if (box.checked === undefined) box.checked = "checked" in box.attributes; // a checked prop is set as an attribute here
        box.checked = !box.checked;
        for (const fn of box.listeners.change || []) fn.call(box, { type: "change", target: box, currentTarget: box });
      }
      if (a.choose) {
        const lab = find(doc.body, (n) => n.localName === "label" && n.textContent.trim().startsWith(a.choose[0]));
        fireValue(lab && find(lab, (n) => n.localName === "select"), "change", a.choose[1]);
      }
      acted.push(visible());
      dots.push(classesOf("dot"));
    } catch (e) {
      acted.push(`ACTION FAILED: ${e.message}`);
    }
  }
  out.push({ hash: loc.hash, text, clicked, acted, dots, after: visible(), disabled: disabledButtons(), anchors: anchors(),
             buttons: buttonLabels(), images: imageSources(), tags: tagCounts() });
}
console.log(JSON.stringify({ steps: out, calls, posts, scrolled, downloads }));
