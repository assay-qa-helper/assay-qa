// A small Markdown reader for artifact bodies: headings, paragraphs, lists, tables, fenced code, inline code, bold and
// links, as vnodes. Everything is a text node: nothing is ever parsed as HTML (no innerHTML), so `<script>` shows as
// text. A link is shown as its text with the address in the title; it is not clickable.
import { html } from "./components.mjs";

const INLINE = /(`[^`\n]+`)|(\*\*[^*\n]+?\*\*)|(\[[^\]\n]+\]\([^)\s]+\))/;

function inline(text) {
  const out = [];
  let rest = String(text);
  while (rest) {
    const m = INLINE.exec(rest);
    if (!m) { out.push(rest); break; }
    if (m.index) out.push(rest.slice(0, m.index));
    const tok = m[0];
    if (m[1]) out.push(html`<code>${tok.slice(1, -1)}</code>`);
    else if (m[2]) out.push(html`<b>${inline(tok.slice(2, -2))}</b>`);
    else {
      const close = tok.indexOf("](");
      out.push(html`<span class="md-link" title=${tok.slice(close + 2, -1)}>${tok.slice(1, close)}</span>`);
    }
    rest = rest.slice(m.index + tok.length);
  }
  return out;
}

const cells = (line) => line.trim().replace(/^\|/, "").replace(/\|$/, "").split("|").map((c) => c.trim());
const isRule = (line) => /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/.test(line) && line.includes("-");
const isTableRow = (line) => line.includes("|");
const LIST = /^\s*([-*+]|\d+[.)])\s+(.*)$/;

export function Markdown({ text }) {
  const lines = String(text || "").replace(/\r\n?/g, "\n").split("\n");
  const blocks = [];
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    if (!line.trim()) { i += 1; continue; }
    if (/^\s*```/.test(line)) {
      const code = [];
      i += 1;
      while (i < lines.length && !/^\s*```/.test(lines[i])) { code.push(lines[i]); i += 1; }
      i += 1;
      blocks.push(html`<pre class="md-code"><code>${code.join("\n")}</code></pre>`);
      continue;
    }
    const h = /^(#{1,6})\s+(.*)$/.exec(line);
    if (h) {
      const level = Math.min(h[1].length + 1, 6); // the page's own title is the h1
      blocks.push(html`<${"h" + level}>${inline(h[2])}<//>`);
      i += 1;
      continue;
    }
    if (isTableRow(line) && i + 1 < lines.length && isRule(lines[i + 1])) {
      const head = cells(line);
      const rows = [];
      i += 2;
      while (i < lines.length && lines[i].trim() && isTableRow(lines[i])) { rows.push(cells(lines[i])); i += 1; }
      blocks.push(html`<table class="md-table"><thead><tr>${head.map((c) => html`<th>${inline(c)}</th>`)}</tr></thead>
        <tbody>${rows.map((r) => html`<tr>${r.map((c) => html`<td>${inline(c)}</td>`)}</tr>`)}</tbody></table>`);
      continue;
    }
    const li = LIST.exec(line);
    if (li) {
      const ordered = /\d/.test(li[1]);
      const items = [];
      while (i < lines.length && LIST.test(lines[i])) { items.push(LIST.exec(lines[i])[2]); i += 1; }
      const Tag = ordered ? "ol" : "ul";
      blocks.push(html`<${Tag}>${items.map((t) => html`<li>${inline(t)}</li>`)}<//>`);
      continue;
    }
    const para = [];
    while (i < lines.length && lines[i].trim() && !/^\s*```/.test(lines[i]) && !/^#{1,6}\s/.test(lines[i])
           && !LIST.test(lines[i])) { para.push(lines[i]); i += 1; }
    blocks.push(html`<p>${inline(para.join(" "))}</p>`);
  }
  return html`<div class="md">${blocks}</div>`;
}
