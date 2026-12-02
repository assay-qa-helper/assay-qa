from assay.cli import arg, command
from assay.cli._common import PROJECT_ARG, backend, project_key
from assay.errors import Invalid


def _link(text: str) -> tuple[str, str]:
    key, _, kind = text.partition(":")
    if not key:
        raise Invalid(f"link {text!r} needs a key, as KEY or KEY:story|bug|other")
    return key, kind or "story"


@command("plan", "create", help="Create a test plan (tests, optionally linked to stories or bugs)",
         args=[arg("--name", required=True), arg("--description", default=""),
               arg("--link", action="append", default=[], help="KEY[:story|bug|other], repeatable"), PROJECT_ARG])
def create(args):
    links = [_link(x) for x in args.link]
    return {"plan": backend().create_plan(project_key(args), args.name, args.description, links).to_dict()}


@command("plan", "add", help="Add tests to a plan (a set key adds a copy of its current tests)", args=[arg("plan_key"), arg("keys", nargs="+")])
def add(args):
    return {"plan": backend().add_to_plan(args.plan_key, args.keys).to_dict()}


@command("plan", "remove", help="Remove tests from a plan", args=[arg("plan_key"), arg("keys", nargs="+")])
def remove(args):
    return {"plan": backend().remove_from_plan(args.plan_key, args.keys).to_dict()}


@command("plan", "link", help="Link a plan to a story or bug key",
         args=[arg("plan_key"), arg("key"), arg("--kind", default="story", choices=["story", "bug", "other"])])
def link(args):
    return {"plan": backend().link_plan(args.plan_key, args.key, args.kind).to_dict()}


@command("plan", "unlink", help="Remove a link from a plan", args=[arg("plan_key"), arg("key")])
def unlink(args):
    return {"plan": backend().unlink_plan(args.plan_key, args.key).to_dict()}


@command("plan", "list", help="List the project's unarchived plans", args=[PROJECT_ARG])
def list_(args):
    return {"plans": [p.to_dict() for p in backend().list_plans(project_key(args))]}


@command("plan", "show", help="Show a plan, its resolved tests and where it stands (each test's final verdict in "
                              "the latest round that had it)", args=[arg("plan_key")])
def show(args):
    svc = backend()
    return {"plan": svc.get_plan(args.plan_key).to_dict(), "tests": svc.plan_tests(args.plan_key),
            "standing": svc.plan_standing(args.plan_key)}


@command("plan", "history", help="The plan's rounds, newest first, with each test's first and final verdict",
         args=[arg("plan_key")])
def history(args):
    rounds = backend().plan_history(args.plan_key)
    return {"history": [{**r, "created_at": r["created_at"].isoformat()} for r in rounds]}


@command("plan", "archive", help="Archive a plan (it leaves the list; history stays)", args=[arg("plan_key")])
def archive(args):
    return {"plan": backend().archive_plan(args.plan_key).to_dict()}


@command("plan", "rename", help="Rename a plan (the description stays unless --description is given)",
         args=[arg("plan_key"), arg("--name", required=True), arg("--description")])
def rename(args):
    return {"plan": backend().rename_plan(args.plan_key, args.name, args.description).to_dict()}
