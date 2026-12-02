"""Bring existing documents and Markdown knowledge bases into Assay."""
from __future__ import annotations

import hashlib
from pathlib import Path

from assay.errors import Invalid
from assay.models import Citation, Source

TEXT_SUFFIXES = (".md", ".markdown", ".txt", ".csv", ".tsv")
CONVERTED_SUFFIXES = (".html", ".htm", ".docx")
UNSUPPORTED = {".pdf": "PDF", ".doc": "old Word (.doc)", ".xlsx": "Excel", ".xls": "Excel", ".pptx": "PowerPoint",
               ".odt": "OpenDocument"}
CATEGORY_TYPES = {
    "heuristics": "heuristic",
    "flows": "flow",
    "locators": "locator",
    "checks": "check",
    "test-data": "test_data",
    "help-docs": "help_doc",
    "confirmed": "domain_rule",
    "scenario-specs": "flow",
    "environments": "environment",
}
SKIP_NAMES = {"README.md", ".gitkeep"}


def _title(text: str, path: Path) -> str:
    for line in text.splitlines():
        if line.startswith("# "):
            return line[2:].strip()
    return path.stem


def _unsupported(path: Path) -> str | None:
    suffix = path.suffix.lower()
    if suffix in TEXT_SUFFIXES or suffix in CONVERTED_SUFFIXES:
        return None
    what = UNSUPPORTED.get(suffix)
    if what == "Excel":
        return "Excel is not supported; export the sheet as CSV"
    if what:
        return f"{what} is not supported; export it as Markdown, text, HTML or Word"
    return "not a document type Assay reads (Markdown, text, CSV, HTML, Word)"


def _read(path: Path) -> str:
    if path.suffix.lower() not in TEXT_SUFFIXES:
        raise Invalid(f"{path.name}: only Markdown and plain text can be read here")
    if not path.is_file():
        raise Invalid(f"file not found: {path}")
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise Invalid(f"{path.name} is not UTF-8 text") from exc


def read_document(path: Path) -> tuple[str, str | None, dict]:
    """Return (text to store, title the document names or None, extra metadata)."""
    path = Path(path)
    if not path.is_file():
        raise Invalid(f"file not found: {path}")
    reason = _unsupported(path)
    if reason:
        raise Invalid(f"{path.name}: {reason}")
    suffix = path.suffix.lower()
    if suffix == ".docx":
        from assay.docconvert import docx_to_text

        text = docx_to_text(path)
        return text, None, {"converted_from": "docx"}
    if suffix in (".html", ".htm"):
        from assay.docconvert import html_to_text

        try:
            raw = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            raw = path.read_text(encoding="latin-1")
        text, title = html_to_text(raw)
        return text, title, {"converted_from": "html"}
    return _read(path), None, {}


def ingest_document(svc, project: str, path: Path, title: str | None = None, origin: str | None = None) -> Source:
    return _ingest(svc, project, Path(path), title, origin)[0]


def _ingest(svc, project: str, path: Path, title: str | None, origin: str | None) -> tuple[Source, bool]:
    """Store a document; an unchanged re-ingest returns the existing source. Returns (source, created)."""
    text, doc_title, meta = read_document(path)
    if not text.strip():
        raise Invalid(f"{path.name}: no text found")
    origin = origin or str(path.resolve())
    sha = hashlib.sha256(text.encode("utf-8")).hexdigest()
    prior = [s for s in svc.find_sources(project, origin) if s.metadata.get("sha256") == sha]
    if prior:
        return prior[-1], False
    meta = {"sha256": sha, "file_name": path.name, **meta}
    return svc.add_source(project, "document", title or doc_title or _title(text, path), text, origin, meta), True


def ingest_folder(svc, project: str, root: Path) -> dict:
    """Ingest every readable document under root (hidden files and folders skipped)."""
    root = Path(root)
    if not root.is_dir():
        raise Invalid(f"not a directory: {root}")
    ingested, unchanged, skipped = [], [], []
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root)
        if not path.is_file() or any(p.startswith(".") for p in rel.parts):
            continue
        reason = _unsupported(path)
        if reason:
            skipped.append({"path": rel.as_posix(), "reason": reason})
            continue
        try:
            src, created = _ingest(svc, project, path, None, None)
        except Invalid as exc:
            skipped.append({"path": rel.as_posix(), "reason": str(exc)})
            continue
        row = {"path": rel.as_posix(), "source_id": str(src.id), "title": src.title}
        (ingested if created else unchanged).append(row)
    return {"ingested": ingested, "unchanged": unchanged, "skipped": skipped}


def import_tree(svc, project: str, root: Path) -> dict:
    root = Path(root)
    if not root.is_dir():
        raise Invalid(f"not a directory: {root}")
    imported, skipped = 0, []
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(root)
        category = rel.parts[0] if len(rel.parts) > 1 else None
        if any(p.startswith(".") for p in rel.parts) or path.name in SKIP_NAMES:
            skipped.append({"path": str(rel), "reason": "not knowledge content"})
            continue
        if category == "credentials":
            skipped.append({"path": str(rel), "reason": "credentials are never imported; use assay secret set"})
            continue
        if category not in CATEGORY_TYPES:
            skipped.append({"path": str(rel), "reason": f"unknown category '{category}'"})
            continue
        if path.suffix.lower() not in TEXT_SUFFIXES:
            skipped.append({"path": str(rel), "reason": "not Markdown or plain text"})
            continue
        text = _read(path)
        origin = str(path.resolve())
        sha = hashlib.sha256(text.encode("utf-8")).hexdigest()
        if any(s.metadata.get("sha256") == sha for s in svc.find_sources(project, origin)):
            skipped.append({"path": str(rel), "reason": "already imported"})
            continue
        src = ingest_document(svc, project, path, origin=origin)
        quote = text.strip()[:500]
        svc.propose_knowledge(project, CATEGORY_TYPES[category], src.title, text,
                              [Citation(src.id, quote)] if quote else [])
        imported += 1
    return {"imported": imported, "skipped": skipped}
