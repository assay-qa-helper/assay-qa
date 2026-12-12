"""Finding PR comment drafts in the temp folder. Files only: no database."""
from __future__ import annotations

import hashlib
import re
from pathlib import Path

NAME_RE = re.compile(r"^pr-check-(.+)-(\d+)-[A-Za-z0-9]{6}$")


def sha256_of(path: Path) -> str:
    """sha256 of a file's text with CRLF and CR read as LF, as saved bodies are (text-mode reads), so a draft written
    with Windows line endings is still recognised once it is saved. LF-only content hashes as its raw bytes."""
    data = path.read_bytes().replace(b"\r\n", b"\n").replace(b"\r", b"\n")
    return hashlib.sha256(data).hexdigest()


def candidates(name: str) -> list[str]:
    """Every `owner/name#n` a draft's file name could stand for (the owner and name may hold dashes)."""
    m = NAME_RE.match(name)
    if not m:
        return []
    head, number = m.groups()
    return [f"{head[:i]}/{head[i + 1:]}#{number}" for i, ch in enumerate(head) if ch == "-" and 0 < i < len(head) - 1]


def flat(ref: str) -> str:
    """A PR ref as a draft's file name spells it: `g/sub/proj!12` and `owner/name#12` become `g-sub-proj-12` and
    `owner-name-12`, without regard to case."""
    return re.sub(r"[#!](\d+)$", r"-\1", ref).replace("/", "-").casefold()


def scan(tmp: Path, pr_refs: set[str]) -> dict:
    """Sort `pr-check-*` files in `tmp` into those that name one known pull request and those that do not."""
    known: dict[str, set[str]] = {}
    for ref in pr_refs:
        known.setdefault(flat(ref), set()).add(ref)
    identified, unidentified = [], []
    if tmp.is_dir():
        for path in sorted(tmp.glob("pr-check-*")):
            m = NAME_RE.match(path.name)
            if not path.is_file() or not m:
                continue
            head, number = m.groups()
            refs = known.get(f"{head}-{number}".casefold(), set())
            if len(refs) == 1:
                identified.append({"file": path.name, "ref": next(iter(refs)), "sha256": sha256_of(path)})
            else:
                unidentified.append({"file": path.name, "reason": "several PR sessions match" if refs
                                     else "no matching PR session"})
    return {"identified": identified, "unidentified": unidentified}
