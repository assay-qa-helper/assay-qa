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


@command("test", "draft", help="Draft a new test from a JSON file {title, preconditions, steps:[{action,expected,basis,citation,app}], "
                              "story_ref, areas:[area keys], knowledge, origin: \"exploration\" (drafted from "
                              "exploration)}",
         args=[PROJECT_ARG, arg("--file", required=True),
               arg("--agent-run", help="the agent run drafting this (its id from the dispatch prompt)")])
def draft(args):
    d = _load(args.file)
    if d.get("origin") == "imported":
        raise Invalid('origin "imported" is set only by assay tm import (a test that came from the tool)')
    areas = d.get("areas") or []
    if not isinstance(areas, list):
        raise Invalid("areas is a list of area keys")
    t = backend().draft_test(project_key(args), d.get("title"), d.get("preconditions", ""), d.get("steps"),
                             d.get("story_ref"), d.get("knowledge_revision_ids", ()), areas=areas,
                             area_ref=d.get("area_ref"),  # legacy single area: one more membership
                             origin=d["origin"] if "origin" in d else None, agent_run_id=args.agent_run)
    return {"test": t.to_dict()}


@command("test", "areas", help="List the areas a test belongs to, and every change to them (who, when)",
         args=[arg("key")])
def areas_(args):
    svc = backend()
    return {"areas": svc.test_areas(args.key), "area_changes": svc.test_area_changes(args.key)}


@command("test", "area-add", help="Add a test to areas (organising: no new version, no approval)",
         args=[arg("key"), arg("areas", nargs="+")])
def area_add(args):
    return {"areas": backend().add_test_areas(args.key, args.areas)}


@command("test", "area-remove", help="Remove a test from areas", args=[arg("key"), arg("areas", nargs="+")])
def area_remove(args):
    return {"areas": backend().remove_test_areas(args.key, args.areas)}


@command("test", "area-move", help="Move a test from one area to another",
         args=[arg("key"), arg("--from", dest="from_area", required=True), arg("--to", dest="to_area", required=True)])
def area_move(args):
    return {"areas": backend().move_test_area(args.key, args.from_area, args.to_area)}


@command("test", "revise", help="Create a new draft version from a JSON file with the fields to change",
         args=[arg("key"), arg("--base-version", type=int, required=True), arg("--file", required=True),
               arg("--agent-run", help="the agent run revising this (its id from the dispatch prompt)")])
def revise(args):
    return {"test": backend().revise_test(args.key, args.base_version, agent_run_id=args.agent_run,
                                          **_load(args.file)).to_dict()}


@command("test", "origin", help="Say which session a test came from (user decision; fixes a wrong guess)",
         args=[arg("key"), arg("--session", required=True, help="a session key, e.g. ACME-W3")])
def origin(args):
    return {"test": backend().set_test_origin(args.key, args.session).to_dict()}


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


@command("test", "reviewed", help="Record the tests a test-reviewer run reviewed in full (the reviewer, before its report)",
         args=[arg("keys", nargs="+"), arg("--agent-run", required=True, help="the reviewer's agent run id")])
def reviewed(args):
    return {"reviews": backend().record_test_reviews(args.keys, args.agent_run)}


@command("test", "review-skip", help="Record that the user said to skip the review of these tests "
                                     "(user decision; main session only)",
         args=[arg("keys", nargs="+"), arg("--note", help="the user's words"),
               arg("--session", help="the session this was said in")])
def review_skip(args):
    return {"reviews": backend().skip_test_reviews(args.keys, args.note, args.session)}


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


@command("test", "history", help="All versions of a test, and its area changes (no versions of their own)",
         args=[arg("key")])
def history(args):
    svc = backend()
    return {"versions": [t.to_dict() for t in svc.test_history(args.key)],
            "area_changes": svc.test_area_changes(args.key)}


@command("test", "executions", help="Every execution a test was an item of, newest first, with verdict and runs",
         args=[arg("key")])
def executions(args):
    rows = backend().test_executions(args.key)
    return {"executions": [{**r, "created_at": r["created_at"].isoformat()} for r in rows]}
