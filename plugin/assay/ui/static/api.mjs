// The page's only way to the server. Every API path is written by the caller as a template literal,
// e.g. get(`/api/p/${project}/tests?${query(params)}`), so a test can check each one exists in api.py.

export class ApiError extends Error {
  constructor(status, code, message) {
    super(message);
    this.status = status;
    this.code = code;
  }
}

// ---- change notifications: every successful write bumps the version, and views that show counts refetch ----

let version = 0;
const listeners = new Set();

export function subscribe(fn) {
  listeners.add(fn);
  return () => listeners.delete(fn);
}

export function changed() {
  version += 1;
  for (const fn of listeners) fn({ version });
}

export function dataVersion() {
  return version;
}

// ---- the session: a 401 or a failed connection means the server stopped or the session ended ----

let stopped = false;
const stopListeners = new Set();

export function onStopped(fn) {
  stopListeners.add(fn);
  if (stopped) fn();
  return () => stopListeners.delete(fn);
}

function markStopped() {
  if (stopped) return;
  stopped = true;
  for (const fn of stopListeners) fn();
}

async function call(method, path, body) {
  const init = { method, credentials: "same-origin", headers: {} };
  if (method === "POST") {
    init.headers["Content-Type"] = "application/json";
    init.headers["X-Assay"] = "1";
    init.body = JSON.stringify(body || {});
  }
  let resp;
  try {
    resp = await fetch(path, init);
  } catch (e) {
    markStopped();
    throw new ApiError(0, "stopped", "Assay UI stopped or signed out — run `assay ui` again");
  }
  if (resp.status === 401) {
    markStopped();
    throw new ApiError(401, "unauthorized", "Assay UI stopped or signed out — run `assay ui` again");
  }
  let data = null;
  try {
    data = await resp.json();
  } catch (e) {
    data = null;
  }
  if (!resp.ok || !data || data.ok !== true) {
    const err = (data && data.error) || {};
    if (method === "POST") changed(); // a refused write (e.g. 409: someone else got there first) still means the data moved: refetch
    throw new ApiError(resp.status, err.code || "error", err.message || `request failed (${resp.status})`);
  }
  if (method === "POST") changed();
  return data;
}

export function get(path) {
  return call("GET", path);
}

export function post(path, body) {
  return call("POST", path, body);
}

// An evidence file's text (console logs, network captures). Evidence is not JSON-wrapped, so it has its own reader.
export async function getText(path) {
  let resp;
  try {
    resp = await fetch(path, { method: "GET", credentials: "same-origin", headers: {} });
  } catch (e) {
    markStopped();
    throw new ApiError(0, "stopped", "Assay UI stopped or signed out — run `assay ui` again");
  }
  if (resp.status === 401) {
    markStopped();
    throw new ApiError(401, "unauthorized", "Assay UI stopped or signed out — run `assay ui` again");
  }
  if (!resp.ok) throw new ApiError(resp.status, "error", `could not load the file (${resp.status})`);
  return resp.text();
}

// The address of a file the browser loads itself (an <img>, a <video>, a download), written like the calls above:
// fileUrl(`/api/evidence/${id}`).
export function fileUrl(path) {
  return path;
}

// A query string from an object, leaving out empty values.
export function query(params) {
  const q = new URLSearchParams();
  for (const [k, v] of Object.entries(params || {})) {
    if (v !== null && v !== undefined && v !== "") q.set(k, String(v));
  }
  return q.toString();
}
