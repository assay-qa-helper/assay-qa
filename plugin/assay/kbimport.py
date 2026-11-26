"""Bring existing documents and Markdown knowledge bases into Assay."""
from __future__ import annotations

import hashlib
from pathlib import Path

from assay.errors import Invalid
from assay.models import Citation, Source

TEXT_SUFFIXES = (".md", ".markdown", ".txt")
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


def _read(path: Path) -> str:
    if path.suffix.lower() not in TEXT_SUFFIXES:
        raise Invalid(f"{path.name}: only Markdown and plain text can be ingested in this version")
    if not path.is_file():
        raise Invalid(f"file not found: {path}")
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise Invalid(f"{path.name} is not UTF-8 text") from exc


def ingest_document(svc, project: str, path: Path, title: str | None = None, origin: str | None = None) -> Source:
    path = Path(path)
    text = _read(path)
    meta = {"sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(), "file_name": path.name}
    return svc.add_source(project, "document", title or _title(text, path), text, origin or str(path.resolve()), meta)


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
