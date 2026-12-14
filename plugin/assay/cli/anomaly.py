import json

from assay.cli import arg, command
from assay.cli._common import PROJECT_ARG, backend, project_key, read_text
from assay.errors import Invalid
from assay.service.anomalies import ANOMALY_CATEGORIES, ANOMALY_STATUSES

_FIELDS = ("area", "role", "environment", "numbers", "repro", "repeated", "exploration_id", "source_id")


@command("anomaly", "record", help="Record something odd seen in the app (JSON: category error|slow|security|other, "
                                   "title, detail, url, message, and optionally area, role, environment, numbers, "
                                   "repro, repeated, exploration_id, source_id). The same cause seen again in one "
                                   "exploration raises its count; secrets are masked before storing",
         args=[arg("--file", required=True), arg("--evidence", action="append", default=[],
                                                 help="an evidence id from `assay evidence add` (repeatable)"),
               arg("--session", help="the session this belongs to"), PROJECT_ARG,
               arg("--agent-run", help="the agent run this record comes from (subagents only)")])
def record(args):
    data = json.loads(read_text(args.file))
    if not isinstance(data, dict):
        raise Invalid("an anomaly is a JSON object")
    return backend().record_anomaly(
        project_key(args), data.get("category"), data.get("title"), str(data.get("detail") or ""), data.get("url"),
        data.get("message"), **{k: data.get(k) for k in _FIELDS}, session_ref=args.session,
        evidence_ids=args.evidence, agent_run_id=args.agent_run)


@command("anomaly", "list", help="List anomalies, most seen first (default: the open ones)",
         args=[PROJECT_ARG, arg("--status", default="open", choices=[*ANOMALY_STATUSES, "all"]),
               arg("--category", choices=list(ANOMALY_CATEGORIES)), arg("--area", help="an area key"),
               arg("--exploration", help="an exploration id"),
               arg("--session", help="a session key or story key: what was recorded in that session")])
def list_(args):
    status = None if args.status == "all" else args.status
    return {"anomalies": [a.to_dict() for a in backend().list_anomalies(project_key(args), status, args.category,
                                                                        args.area, args.exploration,
                                                                        args.session)]}


@command("anomaly", "show", help="Show an anomaly: what happened, where, its numbers, evidence and status",
         args=[arg("key")])
def show(args):
    svc = backend()
    anomaly = svc.get_anomaly(args.key)
    # the files behind its evidence, for a bug draft's attachments (paths inside Assay's evidence store)
    files = []
    for eid in anomaly.evidence:
        path, media = svc.evidence_file(eid)
        files.append({"id": eid, "label": svc.evidence_label(eid), "path": str(path), "media_type": media})
    return {"anomaly": anomaly.to_dict(), "evidence_files": files}


@command("anomaly", "dismiss", help="Dismiss an anomaly with the user's reason (user decision; main session only)",
         args=[arg("key"), arg("--note", required=True, help="the user's reason")])
def dismiss(args):
    return {"anomaly": backend().dismiss_anomaly(args.key, args.note).to_dict()}


@command("anomaly", "bug", help="Link an anomaly to the bug drafted or filed from it (user decision; main session only)",
         args=[arg("key"), arg("--bug", required=True, help="the Assay bug key, e.g. ACME-B3")])
def bug(args):
    return {"anomaly": backend().link_anomaly_bug(args.key, args.bug).to_dict()}


@command("anomaly", "reopen", help="Take back a decision on an anomaly (user decision; main session only)",
         args=[arg("key")])
def reopen(args):
    return {"anomaly": backend().reopen_anomaly(args.key).to_dict()}
