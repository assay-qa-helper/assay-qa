// Assay network capture, start. Run once when a run starts (Playwright MCP "run code" tool, by file name).
// Records every request of this browser context as it finishes, with its headers and textual bodies, in the
// Playwright server's memory. Nothing is returned to the conversation. The gate allows this file only as shipped.
async (page) => {
  const ctx = page.context();
  if (ctx.__assayNet && Array.isArray(ctx.__assayNet.entries)) {
    ctx.__assayNet.entries.length = 0;  // a browser reused for the next run: start from empty
    return 'capturing (restarted)';
  }
  const HARD_LIMIT = 1000000;  // characters kept per body here; Assay trims further after redacting
  const STATIC = new Set(['image', 'font', 'media', 'stylesheet', 'script']);
  const SECRET = /(authorization|cookie|api[-_]?key|token|secret|session|auth|csrf|xsrf|password)/i;
  const TEXT = /json|text|xml|javascript|x-www-form-urlencoded|graphql/i;
  const state = ctx.__assayNet = { entries: [] };
  const mask = (h) => {
    const out = {};
    for (const k of Object.keys(h || {})) out[k] = SECRET.test(k) ? '[redacted, ' + String(h[k]).length + ' chars]' : h[k];
    return out;
  };
  const cut = (e, key, text) => {
    if (text == null) return;
    e[key + '_size'] = text.length;
    e[key] = text.length > HARD_LIMIT ? text.slice(0, HARD_LIMIT) : text;
  };
  const record = async (request, failure) => {
    if (STATIC.has(request.resourceType())) return;
    const e = { ts: Date.now(), method: request.method(), url: request.url(), type: request.resourceType(), status: 0,
                status_text: failure ? String(failure.errorText || 'failed') : '' };
    try { const t = request.timing(); if (t && t.responseEnd >= 0) e.duration = Math.round(t.responseEnd) + 'ms'; } catch (x) {}
    try { e.request_headers = mask(await request.allHeaders()); } catch (x) {}
    try { cut(e, 'request_body', request.postData()); } catch (x) {}
    try {
      const response = await request.response();
      if (response) {
        e.status = response.status();
        e.status_text = response.statusText();
        const headers = await response.allHeaders();
        e.response_headers = mask(headers);
        e.mime_type = headers['content-type'] || null;
        try {
          const bytes = await response.body();
          if (TEXT.test(e.mime_type || '')) cut(e, 'response_body', bytes.toString('utf8'));
          else e.response_body_size = bytes.length;
        } catch (x) { e.response_body_error = String(x.message || x).slice(0, 120); }
      }
    } catch (x) {}
    state.entries.push(e);
  };
  ctx.on('requestfinished', (request) => { record(request, null); });
  ctx.on('requestfailed', (request) => { record(request, request.failure() || {}); });
  return 'capturing';
}
