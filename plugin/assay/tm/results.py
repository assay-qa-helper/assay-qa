"""One Assay execution as the results file of a test-management tool, evidence included per policy.

The MCP server of the tool uploads the file (or directory) by path, so evidence bytes never pass through the model:
evidence is copied from the evidence store into `$ASSAY_HOME/tmp/tm/<execution>/` and referenced from the file.
"""
from __future__ import annotations

import base64
import hashlib
import json
import mimetypes
import re
import shutil
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from assay import paths
from assay.errors import Invalid

EVIDENCE_DEFAULT = {"passed": "final", "failed": "full", "video": "failed"}

# Assay verdict -> the tool's status name; a caller may override single entries with `statuses`.
XRAY_STATUSES = {"pass": "PASSED", "fail": "FAILED", "blocked": "ABORTED", "data_issue": "ABORTED", "not_run": "TODO"}
TESTRAIL_STATUSES = {"pass": "passed", "fail": "failed", "blocked": "blocked", "data_issue": "blocked"}
ALLURE_STATUSES = {"pass": "passed", "fail": "failed", "blocked": "skipped", "data_issue": "skipped",
                   "not_run": "skipped"}
ALLURE_STEP_STATUSES = {"passed": "passed", "assertion_failed": "failed", "mismatch": "failed", "error": "broken",
                        "blocked": "broken", "missing_prerequisite": "broken", "data_issue": "broken",
                        "skipped": "skipped", "not_run": "skipped"}

_FULL_KINDS = ("screenshot", "a11y", "network", "console")  # page HTML is never exported (see export_md)
MIB = 1024 * 1024


@dataclass
class EvidenceFile:
    id: str
    kind: str
    label: str
    name: str
    path: Path
    size_bytes: int
    media_type: str
    sha256: str
    step: int | None = None
    dropped: bool = False


@dataclass
class ItemResult:
    test_key: str
    version: int  # the version that ran
    title: str
    verdict: str  # pass | fail | blocked | data_issue | not_run
    execution_key: str
    tool_key: str | None = None  # the test's key in the tool
    published_version: int | None = None  # the newest version the tool holds
    execution_tool_key: str | None = None
    lines: list[str] = field(default_factory=list)  # comment lines after the verdict line
    steps: list[dict] = field(default_factory=list)
    evidence: list[EvidenceFile] = field(default_factory=list)
    started: int | None = None  # epoch ms
    stopped: int | None = None


def _clean(text: str) -> str:
    """Comments never carry `#` followed by a number (the tools would link it to one of their own issues)."""
    return re.sub(r"#(?=\d)", "", text)


def _size_text(n: int) -> str:
    if n >= MIB:
        return f"{n / MIB:.0f} MB"
    if n >= 1024:
        return f"{n / 1024:.0f} KB"
    return f"{n} B"


def _kind_of(ev) -> str:
    if ev.kind:
        return ev.kind
    return "screenshot" if ev.media_type.startswith("image/") else "video" if ev.media_type.startswith("video/") else "file"


def _select(evidence, verdict: str, policy: dict) -> list:
    mode = "none" if verdict == "not_run" else policy["passed" if verdict == "pass" else "failed"]
    if mode == "none":
        return []
    chosen = []
    if mode in ("steps", "screenshots"):  # every screenshot (one per step), no page snapshot, logs or network
        chosen = [e for e in evidence if _kind_of(e) == "screenshot"]
    elif mode == "full":
        chosen = [e for e in evidence if _kind_of(e) in _FULL_KINDS]
    elif mode == "final":
        shots = [(e.step or 0, n, e) for n, e in enumerate(evidence) if _kind_of(e) == "screenshot"]
        chosen = [max(shots, key=lambda t: t[:2])[2]] if shots else []
    video = policy["video"]
    if video == "all" or (video == "failed" and verdict != "pass"):
        chosen += [e for e in evidence if _kind_of(e) == "video"]
    return chosen


def _materialise(svc, ev, root: Path) -> EvidenceFile:
    src, media = svc.evidence_file(ev.id)
    suffix = Path(ev.label).suffix or mimetypes.guess_extension(media or "") or src.suffix
    slug = re.sub(r"[^A-Za-z0-9]+", "-", Path(ev.label).stem).strip("-")[:40] or "evidence"
    name = f"{str(ev.id)[:8]}-{slug}{suffix}"
    root.mkdir(parents=True, exist_ok=True)
    dest = root / name
    shutil.copyfile(src, dest)
    return EvidenceFile(str(ev.id), _kind_of(ev), ev.label, name, dest, dest.stat().st_size,
                        media or "application/octet-stream", ev.sha256, ev.step)


def _epoch_ms(dt) -> int | None:
    return int(dt.timestamp() * 1000) if dt else None


def collect(svc, execution_key: str, policy: dict | None = None, tool: str = "xray-cloud") -> list[ItemResult]:
    """One ItemResult per item of the execution, with the final verdict (a rerun supersedes), the tool keys from the
    links of `tool` and the evidence the policy keeps, copied under `$ASSAY_HOME/tmp/tm/<execution>/`."""
    policy = {**EVIDENCE_DEFAULT, **(policy or {})}
    execution = svc.get_execution(execution_key)
    project = execution.project_key
    root = paths.tmp_dir() / "tm" / execution.key
    shutil.rmtree(root, ignore_errors=True)
    exec_link = svc.tm_links(project, tool, "execution", execution.key)
    links = {l["assay_key"]: l for l in svc.tm_links(project, tool, "test")}
    subs = [svc.get_execution(k) for k in execution.sub_keys]
    out = []
    for top in execution.items:
        item = top
        for sub in reversed(subs):
            hit = next((i for i in sub.items if i.test_key == top.test_key and i.verdict != "not_run"), None)
            if hit:
                item = hit
                break
        run = None
        finished = [r for r in (svc.get_run(rid) for rid in item.run_ids)
                    if r.status == "finished" and r.voided_at is None]
        if finished and item.verdict != "not_run":
            run = max(finished, key=lambda r: (r.finished_at, r.created_at))
        version = run.test_version if run else item.version
        link = links.get(top.test_key)
        published = max((v["version"] for v in link["versions"]), default=None) if link else None
        res = ItemResult(top.test_key, version, svc.get_test(top.test_key, version).title, item.verdict,
                         execution.key, link["tool_key"] if link else None, published,
                         exec_link[0]["tool_key"] if exec_link else None)
        if run:
            res.steps = [{"name": s.action, "status": s.status, "actual": s.actual, "reason": s.reason}
                         for s in run.steps]
            res.started, res.stopped = _epoch_ms(run.created_at), _epoch_ms(run.finished_at)
            res.evidence = [_materialise(svc, ev, root) for ev in _select(run.evidence, item.verdict, policy)]
            if item.verdict == "data_issue":
                notes = [s.reason or s.actual for s in run.steps if s.status == "data_issue" and (s.reason or s.actual)]
                res.lines.append(f"data issue: {'; '.join(notes) or run.actual or 'not described'}")
            res.lines += [f"Observation: {o}" for o in run.observations]
        out.append(res)
    return out


def _comment(item: ItemResult) -> str:
    lines = [f"Assay verdict: {item.verdict}",
             f"Assay test {item.test_key} v{item.version} · execution {item.execution_key}"]
    if item.published_version is not None and item.published_version > item.version:
        lines.append(f"Assay ran version {item.version} of this test; the tool holds version {item.published_version}")
    lines += item.lines
    lines += [f"left out (size): {e.kind} {_size_text(e.size_bytes)}" for e in item.evidence if e.dropped]
    return _clean("\n".join(lines))


def _status(defaults: dict, override: dict | None, verdict: str) -> str:
    return {**defaults, **(override or {})}[verdict]


def _reset(items) -> None:
    for i in items:
        for e in i.evidence:
            e.dropped = False


def _fit(items, limit_bytes: int, measure) -> list[dict]:
    """Drop evidence until `measure()` fits the limit: videos before anything else, the largest first."""
    _reset(items)
    candidates = sorted(((e, i) for i in items for e in i.evidence),
                        key=lambda p: (p[0].kind != "video", -p[0].size_bytes))
    left_out = []
    for ev, item in candidates:
        if measure() <= limit_bytes:
            break
        ev.dropped = True
        left_out.append({"test_key": item.test_key, "kind": ev.kind, "name": ev.name, "size_bytes": ev.size_bytes,
                         "reason": "size"})
    return left_out


def _kept(item: ItemResult) -> list[EvidenceFile]:
    return [e for e in item.evidence if not e.dropped]


def _attachment_bytes(items) -> int:
    return sum(e.size_bytes for i in items for e in _kept(i))


def write_xray_json(items, out: Path, limit_bytes: int, statuses: dict | None = None) -> dict:
    """Xray JSON import file. The limit applies to the written file, whose evidence is base64 in the file."""
    out = Path(out)
    sendable = [i for i in items if i.tool_key]
    not_sent = [{"test_key": i.test_key, "reason": "test not published"} for i in items if not i.tool_key]
    first = items[0] if items else None

    def doc(with_data: bool) -> dict:
        info = {"summary": _clean(f"Assay execution {first.execution_key}" if first else "Assay execution"),
                "description": "Results of one Assay execution"}
        d = {"info": info, "tests": [
            {"testKey": i.tool_key, "status": _status(XRAY_STATUSES, statuses, i.verdict), "comment": _comment(i),
             "evidence": [{"data": base64.b64encode(e.path.read_bytes()).decode() if with_data else "",
                           "filename": e.name, "contentType": e.media_type} for e in _kept(i)]}
            for i in sendable]}
        if first and first.execution_tool_key:
            d = {"testExecutionKey": first.execution_tool_key, **d}
        return d

    def measure() -> int:
        extra = sum(4 * ((e.size_bytes + 2) // 3) for i in sendable for e in _kept(i))
        return len(json.dumps(doc(False), indent=2, ensure_ascii=False).encode()) + extra

    left_out = _fit(sendable, limit_bytes, measure)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(doc(True), indent=2, ensure_ascii=False), encoding="utf-8")
    return {"path": str(out), "left_out": left_out, "items": len(sendable), "not_sent": not_sent}


def _case_id(tool_key: str):
    m = re.fullmatch(r"[Cc]?(\d+)", tool_key)
    return int(m.group(1)) if m else tool_key


def write_testrail(items, out: Path, limit_bytes: int, statuses: dict | None = None) -> dict:
    """TestRail results file: `results` and `attachments` (by path). The limit applies to the attachment bytes."""
    out = Path(out)
    sendable, not_sent = [], []
    for i in items:
        if not i.tool_key:
            not_sent.append({"test_key": i.test_key, "reason": "test not published"})
        elif i.verdict == "not_run" and "not_run" not in (statuses or {}):
            not_sent.append({"test_key": i.test_key, "reason": "not run"})  # TestRail cannot set Untested
        else:
            sendable.append(i)
    left_out = _fit(sendable, limit_bytes, lambda: _attachment_bytes(sendable))
    doc = {"results": [{"case_id": _case_id(i.tool_key), "status": _status(TESTRAIL_STATUSES, statuses, i.verdict),
                        "comment": _comment(i)} for i in sendable],
           "attachments": [{"case_id": _case_id(i.tool_key), "path": str(e.path)} for i in sendable for e in _kept(i)]}
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(doc, indent=2, ensure_ascii=False), encoding="utf-8")
    return {"path": str(out), "left_out": left_out, "items": len(sendable), "not_sent": not_sent}


GENERIC_REQUIRED = ("pass", "fail", "blocked")  # equals settings.OTHER_TOOL_STATUSES


def write_generic(items, out: Path, limit_bytes: int, statuses: dict, *, tool: str) -> dict:
    """Results for a test-management tool outside the catalog: one entry per test with its tool key, the tool's
    status name, the comment and the evidence as file paths (no bytes, so the publisher may read this file and report
    per test with the server's mapped tools). `statuses` names pass, fail and blocked; data_issue falls back to
    blocked's name, and without not_run not-run tests are not sent. The limit applies to the evidence bytes."""
    missing = [k for k in GENERIC_REQUIRED if not (statuses or {}).get(k)]
    if missing:
        raise Invalid(f"{tool} needs its result status names: set test_management.statuses."
                      f"{', test_management.statuses.'.join(missing)}")
    names = {**statuses, "data_issue": statuses.get("data_issue") or statuses["blocked"]}
    out = Path(out)
    sendable, not_sent = [], []
    for i in items:
        if not i.tool_key:
            not_sent.append({"test_key": i.test_key, "reason": "test not published"})
        elif i.verdict not in names or not names[i.verdict]:
            not_sent.append({"test_key": i.test_key, "reason": "not run"})
        else:
            sendable.append(i)
    left_out = _fit(sendable, limit_bytes, lambda: _attachment_bytes(sendable))
    doc = {"execution": items[0].execution_key if items else None, "tool": tool,
           "execution_tool_key": items[0].execution_tool_key if items else None,
           "items": [{"assay_key": i.test_key, "version": i.version, "tool_key": i.tool_key, "verdict": i.verdict,
                      "status": names[i.verdict], "comment": _comment(i),
                      "evidence": [str(e.path.resolve()) for e in _kept(i)]} for i in sendable],
           "not_sent": not_sent}
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(doc, indent=2, ensure_ascii=False), encoding="utf-8")
    return {"path": str(out), "left_out": left_out, "items": len(sendable), "not_sent": not_sent}


_ALLURE_FILE = re.compile(r"^[^/]*-(result\.json|container\.json|attachment(\.[A-Za-z0-9]+)?)$")


def _clear_allure_dir(out_dir: Path, items) -> None:
    """Make `out_dir` hold only what this write puts there: the uploader sends the whole directory, so a stale result
    or attachment (another execution's) would be published too. Files that are Allure results (`*-result.json`,
    `*-container.json`, `*-attachment*`) are removed; a directory under Assay's own `tmp/tm` is emptied unless it
    holds this execution's evidence copies; any other non-empty directory is refused, nothing in it touched."""
    if not out_dir.exists():
        return
    if not out_dir.is_dir():
        raise Invalid(f"--out {out_dir} is a file; Allure results go into a directory")
    entries = list(out_dir.iterdir())
    if not entries:
        return
    resolved = out_dir.resolve()
    own_root = (paths.tmp_dir() / "tm").resolve()
    evidence = [Path(e.path).resolve() for i in items for e in i.evidence]
    ours = own_root in resolved.parents and not any(resolved == p or resolved in p.parents for p in evidence)
    if not ours and not all(p.is_file() and _ALLURE_FILE.match(p.name) for p in entries):
        raise Invalid(f"--out {out_dir} holds other files; choose an empty or new directory for the Allure results")
    for p in entries:
        if p.is_dir() and not p.is_symlink():
            shutil.rmtree(p)
        else:
            p.unlink()


def write_allure(items, out_dir: Path, limit_bytes: int, statuses: dict | None = None) -> dict:
    """allure-results directory: one `<uuid>-result.json` per test, its attachments copied next to it. Stale Allure
    files in the directory are removed first; a directory holding anything else is refused (`_clear_allure_dir`)."""
    out_dir = Path(out_dir)
    _clear_allure_dir(out_dir, items)
    out_dir.mkdir(parents=True, exist_ok=True)
    left_out = _fit(items, limit_bytes, lambda: _attachment_bytes(items))
    for i in items:
        uid = str(uuid.uuid5(uuid.NAMESPACE_URL, f"assay/{i.execution_key}/{i.test_key}"))
        status = _status(ALLURE_STATUSES, statuses, i.verdict)
        steps = [{"name": s["name"], "status": ALLURE_STEP_STATUSES.get(s["status"], "broken"),
                  "stage": "finished",
                  "statusDetails": {"message": _clean(s["reason"] or s["actual"] or "")}, "attachments": []}
                 for s in i.steps]
        attachments = []
        for e in _kept(i):
            source = f"{uid}-{e.id[:8]}-attachment{e.path.suffix}"
            shutil.copyfile(e.path, out_dir / source)
            att = {"name": e.label, "source": source, "type": e.media_type}
            step = steps[e.step - 1] if e.step and 0 < e.step <= len(steps) else None
            (step["attachments"] if step else attachments).append(att)
        labels = [{"name": "suite", "value": i.execution_key}]
        if i.tool_key:
            labels.append({"name": "ALLURE_ID", "value": i.tool_key})
        doc = {"uuid": uid, "historyId": hashlib.md5(i.test_key.encode()).hexdigest(), "name": i.title,
               "fullName": f"{i.test_key} v{i.version}", "status": status, "stage": "finished",
               "statusDetails": {"message": _comment(i)}, "steps": steps, "attachments": attachments,
               "labels": labels}
        if i.started:
            doc["start"], doc["stop"] = i.started, i.stopped or i.started
        (out_dir / f"{uid}-result.json").write_text(json.dumps(doc, indent=2, ensure_ascii=False), encoding="utf-8")
    return {"path": str(out_dir), "left_out": left_out, "items": len(items), "not_sent": []}
