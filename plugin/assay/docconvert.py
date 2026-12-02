"""Turn HTML and Word exports into plain text that knowledge can quote exactly.

Standard library only. The output is what gets stored and cited, so it is plain and stable:
headings become '# ', list items '- ', table rows 'a | b'."""
from __future__ import annotations

import re
import zipfile
from html import unescape
from html.parser import HTMLParser
from xml.etree import ElementTree

from assay.errors import Invalid

_BLOCK = {"p", "div", "section", "article", "header", "footer", "blockquote", "pre", "dl", "dt", "dd",
          "ul", "ol", "table", "thead", "tbody", "br", "hr", "main", "nav", "aside", "figure", "figcaption"}
_SKIP = {"script", "style", "noscript", "template", "svg", "head"}


class _HTMLText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.lines: list[str] = []
        self.cur = ""
        self.skip = 0
        self.title = ""
        self.in_title = False
        self.cells: list[str] | None = None

    def _flush(self):
        text = re.sub(r"\s+", " ", self.cur).strip()
        if text and text not in ("#", "##", "###", "####", "#####", "######", "-"):
            self.lines.append(text)
        self.cur = ""

    def handle_starttag(self, tag, attrs):
        if tag == "title":
            self.in_title = True
        if tag in _SKIP:
            self.skip += 1
            return
        if self.skip:
            return
        if re.fullmatch(r"h[1-6]", tag):
            self._flush()
            self.cur = "#" * int(tag[1]) + " "
        elif tag == "li":
            self._flush()
            self.cur = "- "
        elif tag == "tr":
            self._flush()
            self.cells = []
        elif tag in ("td", "th") and self.cells is not None:
            self.cur = ""
        elif tag in _BLOCK:
            self._flush()

    def handle_endtag(self, tag):
        if tag == "title":
            self.in_title = False
        if tag in _SKIP:
            self.skip = max(0, self.skip - 1)
            return
        if self.skip:
            return
        if tag in ("td", "th") and self.cells is not None:
            self.cells.append(re.sub(r"\s+", " ", self.cur).strip())
            self.cur = ""
        elif tag == "tr" and self.cells is not None:
            row = " | ".join(self.cells)
            if row.strip(" |"):
                self.lines.append(row)
            self.cells = None
        elif re.fullmatch(r"h[1-6]", tag) or tag == "li" or tag in _BLOCK:
            self._flush()

    def handle_data(self, data):
        if self.in_title:
            self.title += data
        if not self.skip:
            self.cur += data


def html_to_text(raw: str) -> tuple[str, str | None]:
    """Return (text, title from <title> or None)."""
    parser = _HTMLText()
    parser.feed(raw)
    parser.close()
    parser._flush()
    return "\n\n".join(parser.lines), (re.sub(r"\s+", " ", unescape(parser.title)).strip() or None)


_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def _para_text(p) -> str:
    out = []
    for node in p.iter():
        if node.tag == _W + "t" and node.text:
            out.append(node.text)
        elif node.tag == _W + "tab":
            out.append("\t")
        elif node.tag in (_W + "br", _W + "cr"):
            out.append("\n")
    return "".join(out).strip()


def docx_to_text(data_path) -> str:
    try:
        with zipfile.ZipFile(data_path) as z:
            root = ElementTree.fromstring(z.read("word/document.xml"))
    except (zipfile.BadZipFile, KeyError, ElementTree.ParseError) as exc:
        raise Invalid("not a readable Word (.docx) file") from exc
    body = root.find(_W + "body")
    lines = []
    for block in (body if body is not None else []):
        if block.tag == _W + "p":
            text = _para_text(block)
            if not text:
                continue
            style = block.find(f"{_W}pPr/{_W}pStyle")
            val = (style.get(_W + "val") or "") if style is not None else ""
            m = re.match(r"(?i)heading\s*(\d)", val)
            level = int(m.group(1)) if m else (1 if re.match(r"(?i)title$", val) else 0)
            numbered = block.find(f"{_W}pPr/{_W}numPr") is not None
            if level:
                lines.append("#" * min(level, 6) + " " + text)
            elif numbered or re.match(r"(?i)list", val):
                lines.append("- " + text)
            else:
                lines.append(text)
        elif block.tag == _W + "tbl":
            for tr in block.iter(_W + "tr"):
                cells = [" ".join(_para_text(p) for p in tc.iter(_W + "p")).strip() for tc in tr.iter(_W + "tc")]
                if any(cells):
                    lines.append(" | ".join(cells))
    return "\n\n".join(lines)
