import json
import os
from pathlib import Path

from assay import connectors, paths
from assay.cli import arg, command
from assay.cli._common import PROJECT_ARG, backend, project_key, read_text
from assay.errors import Invalid, PartiallyCreated


def _bug_project(project) -> str:
    return ((project.settings or {}).get("bugs") or {}).get("project") or project.key


@command("bug", "fields", help="Fields of the tracker's bug type (required ones and allowed values) to fill before "
                               "creating a bug",
         args=[arg("--type", default=None, help="issue type name (default: the tracker's bug type, Bug)"), PROJECT_ARG])
def fields(args):
    svc = backend()
    project = svc.get_project(project_key(args))
    conn = connectors.for_project(project)
    if not hasattr(conn, "bug_fields"):
        raise Invalid("listing bug fields is not supported for this tracker; ask the user which fields to set")
    if args.type:
        return {"fields": conn.bug_fields(_bug_project(project), args.type)}
    return {"fields": conn.bug_fields(_bug_project(project))}


TRACKER_KEYS = ("project", "fields", "links", "attachments")


def _check_draft(draft: dict) -> None:
    unknown = set(draft) - {"summary", "description", "runs", "tests", *TRACKER_KEYS}
    if unknown:
        raise Invalid(f"unknown bug draft field(s): {', '.join(sorted(unknown))}")
    for name in ("runs", "tests", "links", "attachments"):
        if draft.get(name) is not None and not isinstance(draft[name], list):
            raise Invalid(f"{name} must be a list")
    if draft.get("fields") is not None and not isinstance(draft["fields"], dict):
        raise Invalid("fields must be an object")


def _guard_attachments(svc, attachments) -> None:
    """Page HTML stays in Assay: refuse its stored copy, and any .html/.htm file under Assay's tmp folder."""
    stored = None
    tmp = Path(os.path.realpath(paths.tmp_dir()))
    for item in attachments or []:
        raw = item.get("path") if isinstance(item, dict) else item
        if not isinstance(raw, str):
            continue
        real = Path(os.path.realpath(os.path.expanduser(raw)))
        if stored is None:
            stored = {os.path.realpath(p) for p in svc.page_html_paths()}
        if str(real) in stored or (real.suffix.lower() in (".html", ".htm") and tmp in real.parents):
            raise Invalid("page HTML stays in Assay; attach a screenshot instead")


def _payload(svc, draft: dict, current: dict | None = None) -> dict:
    """What a draft keeps for filing it later: the tracker project, fields, links and attachments. For an update
    (`current` given) every key the file names is applied — an empty list, object or null clears it — and only
    keys it leaves out keep their value."""
    _check_draft(draft)
    _guard_attachments(svc, draft.get("attachments"))
    merged = dict(current or {})
    merged.update({k: draft[k] for k in TRACKER_KEYS if k in draft})
    return {k: v for k, v in merged.items() if k in TRACKER_KEYS and v not in (None, "", [], {})}


def _file(svc, project, draft: dict) -> tuple[str, list[str]]:
    """File the draft; returns the tracker key and the steps that failed after the issue was created (the key
    exists then: it is kept, and the issue is never created twice)."""
    for field in ("summary", "description"):
        if not str(draft.get(field) or "").strip():
            raise Invalid(f"the bug draft needs a {field}")
    _guard_attachments(svc, draft.get("attachments"))
    conn = connectors.for_project(project)
    tracker_project = draft.get("project") or _bug_project(project)
    links = [(l["type"], l["key"]) for l in draft.get("links") or []]
    try:
        return conn.create_issue(tracker_project, draft["summary"], draft["description"], fields=draft.get("fields") or {},
                                 links=links, attachments=draft.get("attachments") or []), []
    except PartiallyCreated as exc:
        return exc.key, exc.problems


def _incomplete_note(problems: list[str]) -> str | None:
    return ("created; still to do by hand in the tracker: " + "; ".join(problems)) if problems else None


@command("bug", "draft", help="Save a bug draft (JSON: summary, description, runs, tests, and for filing: project, "
                              "fields, links, attachments); it waits for the user",
         args=[arg("--file", required=True), PROJECT_ARG, arg("--agent-run", help="the agent run this record comes from (subagents only)")])
def draft(args):
    data = json.loads(read_text(args.file))
    if not isinstance(data, dict):
        raise Invalid("a bug draft is a JSON object")
    payload = _payload(backend(), data)
    bug = backend().draft_bug(project_key(args), str(data.get("summary") or ""), str(data.get("description") or ""),
                              payload, data.get("runs") or [], data.get("tests") or [],
                              agent_run_id=args.agent_run)
    return {"bug": bug.to_dict()}


@command("bug", "update", help="Change a bug draft from a JSON file (any of the draft's fields; runs and tests are "
                               "added)", args=[arg("key"), arg("--file", required=True)])
def update(args):
    data = json.loads(read_text(args.file))
    if not isinstance(data, dict):
        raise Invalid("a bug draft is a JSON object")
    svc = backend()
    current = svc.get_bug(args.key)
    payload = _payload(svc, data, current.fields)
    bug = svc.update_bug(args.key, data.get("summary"), data.get("description"), payload,
                         data.get("runs") or [], data.get("tests") or [])
    return {"bug": bug.to_dict()}


def _no_agent_run_with_key(args) -> None:
    if args.agent_run:
        raise Invalid("--agent-run applies only when this command creates the bug; the draft already records its "
                      "agent run")


@command("bug", "create", help="File an approved bug in the tracker (main session only): a saved draft by its key, "
                               "or a JSON draft file; Assay keeps it with the tracker key",
         args=[arg("key", nargs="?", help="a saved draft, e.g. ACME-B3"), arg("--file"), PROJECT_ARG,
               arg("--agent-run", help="the agent run this record comes from (subagents only)")])
def create(args):
    svc = backend()
    if bool(args.key) == bool(args.file):
        raise Invalid("name a saved draft (assay bug create ACME-B3) or give --file, not both")
    if args.key:
        _no_agent_run_with_key(args)
        bug = svc.get_bug(args.key)
        if bug.status != "draft":
            raise Invalid(f"{bug.key} is {bug.status}; only a draft is filed")
        project = svc.get_project(bug.project_key)
        tracker_key, problems = _file(svc, project, {**bug.fields, "summary": bug.summary,
                                                    "description": bug.description})
        bug = svc.mark_bug_filed(bug.key, tracker_key, connectors.issue_url(project, tracker_key),
                                 note=_incomplete_note(problems))
        return {"key": tracker_key, "bug": bug.to_dict(), "incomplete": problems}
    data = json.loads(read_text(args.file))
    _check_draft(data)
    project = svc.get_project(project_key(args))
    tracker_key, problems = _file(svc, project, data)
    bug = svc.record_filed_bug(project.key, tracker_key, data["summary"], connectors.issue_url(project, tracker_key),
                               data.get("description") or "", data.get("runs") or [], data.get("tests") or [],
                               note=_incomplete_note(problems), agent_run_id=args.agent_run)
    return {"key": tracker_key, "bug": bug.to_dict(), "incomplete": problems}


@command("bug", "link", help="Record a tracker issue filed another way (by hand, or through the tracker's MCP): for "
                             "a saved draft, or as a new bug with --summary and the runs and tests it came from",
         args=[arg("key", nargs="?"), arg("--tracker-key", required=True), arg("--summary"),
               arg("--run", action="append", default=[]), arg("--test", action="append", default=[]), PROJECT_ARG,
               arg("--agent-run", help="the agent run this record comes from (subagents only)")])
def link(args):
    svc = backend()
    if args.key:
        _no_agent_run_with_key(args)
        bug = svc.get_bug(args.key)
        project = svc.get_project(bug.project_key)
        bug = svc.mark_bug_filed(bug.key, args.tracker_key, connectors.issue_url(project, args.tracker_key))
        return {"bug": bug.to_dict()}
    if not args.summary:
        raise Invalid("without a draft key, give --summary")
    project = svc.get_project(project_key(args))
    bug = svc.record_filed_bug(project.key, args.tracker_key, args.summary,
                               connectors.issue_url(project, args.tracker_key), "", args.run, args.test,
                               agent_run_id=args.agent_run)
    return {"bug": bug.to_dict()}


@command("bug", "dismiss", help="Dismiss a bug draft (not a bug after all)", args=[arg("key"), arg("--note")])
def dismiss(args):
    return {"bug": backend().dismiss_bug(args.key, args.note).to_dict()}


@command("bug", "show", help="Show a bug: its text, status, tracker issue, runs and tests", args=[arg("key")])
def show(args):
    return {"bug": backend().get_bug(args.key).to_dict()}


@command("bug", "list", help="List bugs (newest first), by status, test or run",
         args=[arg("--status"), arg("--test"), arg("--run"), PROJECT_ARG])
def list_(args):
    return {"bugs": [b.to_dict() for b in backend().list_bugs(project_key(args), args.status, args.test, args.run)]}


@command("bug", "import", help="Keep bugs filed before Assay kept them: fetched tracker issues that name the tests that "
                               "found them ('Found by ACME-T5'); --dry-run lists them without saving",
         args=[arg("--dry-run", action="store_true"), PROJECT_ARG])
def import_(args):
    found = backend().import_filed_bugs(project_key(args), dry_run=args.dry_run)
    return {"dry_run": args.dry_run, "bugs": found}
