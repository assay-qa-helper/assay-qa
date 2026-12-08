"""Read-only report of files in run tmp folders that were never attached as evidence.

Reads names, sizes and sha256 hashes only; never opens a file for display, copies or deletes.
"""
from __future__ import annotations

import hashlib
import re
import uuid
from pathlib import Path

from assay import paths
from assay.service import runs


_RAW_HTML = re.compile(r"(?i)^step-?0*(\d+)\.html?$")


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _is_uuid(name: str) -> bool:
    try:
        return str(uuid.UUID(name)) == name.lower()
    except ValueError:
        return False


def sweep(svc, project: str | None = None, run_id: str | None = None) -> dict:
    """Unattached files per run. `unknown_folders` (folders that match no run) is empty whenever a project or run
    filter is given. A file over runs.MAX_EVIDENCE_BYTES is listed with sha256 None and too_large True, unhashed."""
    root = paths.tmp_dir()
    out = {"runs": [], "unknown_folders": []}
    if not root.is_dir():
        return out
    with svc.db.connect() as conn:
        rows = conn.execute("""select r.id, r.status, t.key as test_key, p.key as project_key
                               from runs r join test_versions v on v.id = r.test_version_id
                               join tests t on t.id = v.test_id join projects p on p.id = t.project_id""").fetchall()
        known = {str(r["id"]): r for r in rows}
        attached: dict[str, set[str]] = {}
        html_steps: dict[str, set[int]] = {}  # steps with stored page HTML (redacted: its hash is not the file's)
        for e in conn.execute("select run_id, sha256, step, kind from evidence").fetchall():
            attached.setdefault(str(e["run_id"]), set()).add(e["sha256"])
            if e["kind"] == "page_html" and e["step"] is not None:
                html_steps.setdefault(str(e["run_id"]), set()).add(e["step"])
    for folder in sorted(root.iterdir()):
        if folder.is_symlink() or not folder.is_dir() or not _is_uuid(folder.name):
            continue
        run = known.get(folder.name)
        if run is None:
            if project is None and run_id is None:
                out["unknown_folders"].append(str(folder))
            continue
        if (project and run["project_key"] != project) or (run_id and folder.name != run_id):
            continue
        have = attached.get(folder.name, set())
        html_have = html_steps.get(folder.name, set())
        loose = []
        for f in sorted(folder.rglob("*")):
            if f.is_symlink() or not f.is_file():
                continue
            m = _RAW_HTML.match(f.name) if f.parent == folder else None
            if m and int(m.group(1)) in html_have:  # attached as page HTML already; only the redacted copy is stored
                continue
            size = f.stat().st_size
            too_large = size > runs.MAX_EVIDENCE_BYTES  # such a file could not be attached; do not read it
            sha = None if too_large else _sha256(f)
            if sha is not None and sha in have:
                continue
            rel = f.relative_to(folder)
            item = {"path": str(f), "size_bytes": size, "sha256": sha,
                    "raw_network": rel.parts[0] == "net" and len(rel.parts) > 1}
            if too_large:
                item["too_large"] = True
            loose.append(item)
        if loose:
            out["runs"].append({"run_id": folder.name, "test_key": run["test_key"], "run_status": run["status"],
                                "folder": str(folder), "unattached": loose})
    return out
