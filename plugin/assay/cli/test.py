import json

from assay.cli import arg, command
from assay.cli._common import PROJECT_ARG, backend, project_key, read_text
from assay.errors import Invalid


def _load(path):
    try:
        data = json.loads(read_text(path))
    except json.JSONDecodeError as exc:
        raise Invalid(f"{path} is not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise Invalid("test file must be a JSON object")
    if "knowledge" in data:
        data["knowledge_revision_ids"] = data.pop("knowledge")
    return data


@command("test", "draft", help="Draft a new test from a JSON file {title, preconditions, steps:[{action,expected,basis,citation}], "
                              "story_ref, area_ref, knowledge}",
         args=[PROJECT_ARG, arg("--file", required=True)])
def draft(args):
    d = _load(args.file)
    t = backend().draft_test(project_key(args), d.get("title"), d.get("preconditions", ""), d.get("steps"),
                             d.get("story_ref"), d.get("knowledge_revision_ids", ()), d.get("area_ref"))
    return {"test": t.to_dict()}


@command("test", "revise", help="Create a new draft version from a JSON file with the fields to change",
         args=[arg("key"), arg("--base-version", type=int, required=True), arg("--file", required=True)])
def revise(args):
    return {"test": backend().revise_test(args.key, args.base_version, **_load(args.file)).to_dict()}


@command("test", "approve", help="Approve the latest version of a test (user approval required)",
         args=[arg("key"), arg("--version", type=int, required=True),
               arg("--accept-observed", action="store_true",
                   help="approve although some steps only describe current behaviour (observed)")])
def approve(args):
    return {"test": backend().approve_test(args.key, args.version, args.accept_observed).to_dict()}


@command("test", "retire", help="Retire a test", args=[arg("key"), arg("--base-version", type=int, required=True)])
def retire(args):
    return {"test": backend().retire_test(args.key, args.base_version).to_dict()}


@command("test", "show", help="Show a test version (default: latest)", args=[arg("key"), arg("--version", type=int)])
def show(args):
    return {"test": backend().get_test(args.key, args.version).to_dict()}


@command("test", "list", help="List tests (latest version of each)", args=[PROJECT_ARG, arg("--status"), arg("--area"),
                                                              arg("--marks", choices=["obsolete", "needs_change"])])
def list_(args):
    return {"tests": [t.to_dict() for t in backend().list_tests(project_key(args), args.status, args.area, args.marks)]}


@command("test", "obsolete", help="Mark a test obsolete: it is never run (user decision)", args=[arg("key")])
def obsolete(args):
    return {"key": args.key, "marks": backend().mark_obsolete(args.key)}


@command("test", "restore", help="Remove a test's obsolete mark", args=[arg("key")])
def restore(args):
    return {"key": args.key, "marks": backend().restore_test(args.key)}


@command("test", "needs-change", help="Mark a test as needing a change (it still runs, with a warning), or clear the mark",
         args=[arg("key"), arg("--note", help="what must change"), arg("--clear", action="store_true")])
def needs_change(args):
    if args.clear == bool(args.note):
        raise Invalid("give --note \"what must change\" or --clear")
    svc = backend()
    return {"key": args.key, "marks": svc.clear_needs_change(args.key) if args.clear
            else svc.mark_needs_change(args.key, args.note)}


@command("test", "history", help="All versions of a test", args=[arg("key")])
def history(args):
    return {"versions": [t.to_dict() for t in backend().test_history(args.key)]}


@command("test", "executions", help="Every execution a test was an item of, newest first, with verdict and runs",
         args=[arg("key")])
def executions(args):
    rows = backend().test_executions(args.key)
    return {"executions": [{**r, "created_at": r["created_at"].isoformat()} for r in rows]}
