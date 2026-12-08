"""Finding PR comment drafts in the temp folder. Files only: no database."""
from __future__ import annotations

import hashlib
import re
from pathlib import Path

NAME_RE = re.compile(r"^pr-check-(.+)-(\d+)-[A-Za-z0-9]{6}$")


def sha256_of(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def candidates(name: str) -> list[str]:
    """Every `owner/name#n` a draft's file name could stand for (the owner and name may hold dashes)."""
    m = NAME_RE.match(name)
    if not m:
        return []
    head, number = m.groups()
    return [f"{head[:i]}/{head[i + 1:]}#{number}" for i, ch in enumerate(head) if ch == "-" and 0 < i < len(head) - 1]


def scan(tmp: Path, pr_refs: set[str]) -> dict:
    """Sort `pr-check-*` files in `tmp` into those that name one known pull request and those that do not."""
    known: dict[str, set[str]] = {}
    for ref in pr_refs:
        known.setdefault(ref.lower(), set()).add(ref)
    identified, unidentified = [], []
    if tmp.is_dir():
        for path in sorted(tmp.glob("pr-check-*")):
            if not path.is_file() or not NAME_RE.match(path.name):
                continue
            refs = {r for c in candidates(path.name) for r in known.get(c.lower(), ())}
            if len(refs) == 1:
                identified.append({"file": path.name, "ref": next(iter(refs)), "sha256": sha256_of(path)})
            else:
                unidentified.append({"file": path.name, "reason": "several PR sessions match" if refs
                                     else "no matching PR session"})
    return {"identified": identified, "unidentified": unidentified}
