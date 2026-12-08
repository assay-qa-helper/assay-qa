"""Reduce a page's HTML to what is safe to keep as evidence: no scripts, no typed or hidden input values, no URL
tokens, no event handlers. The document is rebuilt from a tolerant parse, so malformed input cannot smuggle content
through. Secret scrubbing (known values) is a separate step applied to this function's output."""
from __future__ import annotations

import html
import re
from html.parser import HTMLParser

from assay.network import redact_url

URL_ATTRS = ("href", "src", "action", "formaction", "poster", "xlink:href", "background", "cite")
_REFRESH = re.compile(r"(?is)^(\s*[^;,]*[;,]\s*(?:url\s*=\s*)?)(['\"]?)(.*?)\2\s*$")
BUTTON_TYPES = ("submit", "button", "reset")
META_SECRET = re.compile(r"(?i)csrf|xsrf|token")
_CTRL = re.compile(r"[\x00-\x20]+")


def _clean_refresh(value: str) -> str:
    m = _REFRESH.match(value)
    if not m:
        return value
    return m.group(1) + m.group(2) + _clean_url(m.group(3)) + m.group(2)


def _clean_url(value: str) -> str:
    if _CTRL.sub("", value).lower().startswith("javascript:"):
        return "#"
    try:
        return redact_url(value)
    except ValueError:
        return "#"


def _clean_srcset(value: str) -> str:
    """Parse srcset as the HTML spec does: a URL (any non-space run, so it may hold commas), then an
    optional descriptor up to the next comma outside parentheses."""
    out: list[str] = []
    i, n = 0, len(value)
    while i < n:
        while i < n and (value[i].isspace() or value[i] == ","):
            i += 1
        if i >= n:
            break
        j = i
        while j < n and not value[j].isspace():
            j += 1
        url = value[i:j]
        i = j
        descriptor = ""
        if url.endswith(","):
            url = url.rstrip(",")
        else:
            depth, k = 0, i
            while k < n:
                ch = value[k]
                if ch == "(":
                    depth += 1
                elif ch == ")":
                    depth = max(0, depth - 1)
                elif ch == "," and depth == 0:
                    break
                k += 1
            descriptor = " ".join(value[i:k].split())
            i = k
        if url:
            out.append(" ".join(p for p in (_clean_url(url), descriptor) if p))
    return ", ".join(out)


class _Redactor(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.out: list[str] = []
        self.in_script = False
        self.in_textarea = False

    def _attrs(self, tag: str, attrs) -> str:
        attrs = [(k.lower(), v) for k, v in attrs]
        names = dict(attrs)
        kind = (names.get("type") or "").strip().lower()
        meta_secret = tag == "meta" and any(
            META_SECRET.search(names.get(k) or "") for k in ("name", "http-equiv"))
        parts = []
        for k, v in attrs:
            if k.startswith("on") or k == "srcdoc":
                continue
            if tag == "input" and k == "value" and kind not in BUTTON_TYPES:
                continue
            if v is None:
                parts.append(k)
                continue
            if k in URL_ATTRS or (k == "data" and tag == "object"):
                v = _clean_url(v)
            elif k == "ping":
                v = " ".join(_clean_url(u) for u in v.split())
            elif k == "srcset":
                v = _clean_srcset(v)
            elif tag == "meta" and k == "content" and (names.get("http-equiv") or "").strip().lower() == "refresh":
                v = _clean_refresh(v)
            elif meta_secret and k == "content":
                v = "[redacted]"
            parts.append(f'{k}="{html.escape(v, quote=True)}"')
        return "".join(" " + p for p in parts)

    def handle_starttag(self, tag, attrs):
        if tag == "script":
            self.in_script = True
            return
        if tag == "textarea":
            self.in_textarea = True
        self.out.append(f"<{tag}{self._attrs(tag, attrs)}>")

    def handle_startendtag(self, tag, attrs):
        if tag == "script":
            return
        self.out.append(f"<{tag}{self._attrs(tag, attrs)} />")

    def handle_endtag(self, tag):
        if tag == "script":
            self.in_script = False
            return
        if tag == "textarea":
            self.in_textarea = False
        self.out.append(f"</{tag}>")

    def _keep(self) -> bool:
        return not (self.in_script or self.in_textarea)

    def handle_data(self, data):
        if self._keep():
            self.out.append(data)

    def handle_entityref(self, name):
        if self._keep():
            self.out.append(f"&{name};")

    def handle_charref(self, name):
        if self._keep():
            self.out.append(f"&#{name};")

    def handle_comment(self, data):
        if self._keep():
            self.out.append(f"<!--{data}-->")

    def handle_decl(self, decl):
        self.out.append(f"<!{decl}>")

    def handle_pi(self, data):
        if self._keep():
            self.out.append(f"<?{data}>")

    def unknown_decl(self, data):
        if self._keep():
            self.out.append(f"<![{data}]>")


def redact_html(text: str) -> str:
    parser = _Redactor()
    parser.feed(text)
    parser.close()
    return "".join(parser.out)
