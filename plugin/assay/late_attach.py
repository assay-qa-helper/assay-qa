"""Attach files left in a finished run's tmp folder as evidence, marked as attached after the run."""
from __future__ import annotations

import json
import re
import tempfile
from pathlib import Path

from assay import evidence_sweep, paths
from assay import network as netmod
from assay.errors import Invalid

STEP_FREE_KINDS = ("network", "video", "console")
_STEP_NAME = re.compile(r"(?i)step-?0*(\d+)")


def _status(svc, run_id: str) -> str:
    with svc.db.connect() as conn:
        return svc._run_row(conn, run_id)["status"]


def _attach_one(svc, run_id, file: Path, step, kind, label):
    ev = svc.add_evidence(run_id, file, label or f"{file.name} (attached after the run)", step, kind, after_run=True)
    return ev.to_dict()


def attach(svc, run_id, file: Path | None, step: int | None, kind: str | None, label: str | None,
           network: bool = False) -> dict:
    run_id = str(run_id)
    if _status(svc, run_id) == "running":
        raise Invalid("the run is still running; use assay run evidence")
    if network == (file is not None):
        raise Invalid("pass exactly one of a file or --network")
    if network:
        return _attach_network(svc, run_id, label)
    file = Path(file)
    try:
        target = file.resolve()
    except OSError:
        raise Invalid(f"cannot resolve {file}") from None
    found = evidence_sweep.sweep(svc, run_id=run_id)
    loose = {Path(f["path"]).resolve() for r in found["runs"] for f in r["unattached"]}
    net_dir = (paths.tmp_dir() / run_id / "net").resolve()
    if net_dir in target.parents:
        raise Invalid("raw network files are attached with --network, which redacts them")
    if file.is_symlink() or target not in loose:
        raise Invalid(f"{file} is not an unattached file of run {run_id}; list them with: assay evidence sweep --run {run_id}")
    if step is None:
        m = _STEP_NAME.search(file.name)
        step = int(m.group(1)) if m else None
    if step is None and kind not in STEP_FREE_KINDS:
        raise Invalid("which step is this for? pass --step N (only network, video and console evidence may have no step)")
    return {"evidence": [_attach_one(svc, run_id, target, step, kind, label)]}


def _attach_network(svc, run_id: str, label: str | None) -> dict:
    folder = paths.tmp_dir() / run_id / "net"
    data = netmod.build(folder)
    label = label or f"network: {data['count']} requests, {data['failed']} failed (attached after the run)"
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "network.json"
        out.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        ev = svc.add_evidence(run_id, out, label, None, "network", after_run=True)
    return {"evidence": [ev.to_dict()], "requests": data["count"], "failed": data["failed"]}
