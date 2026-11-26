from assay.cli import arg, command
from assay.cli._common import PROJECT_ARG, backend, project_key


@command("question", "open", help="Open a question about a discrepancy or unknown",
         args=[arg("text"), PROJECT_ARG, arg("--source", action="append", default=[]),
               arg("--knowledge", action="append", default=[])])
def open_(args):
    q = backend().open_question(project_key(args), args.text, args.source, args.knowledge)
    return {"question": q.to_dict()}


@command("question", "resolve", help="Resolve a question, optionally linking the knowledge revision that answers it",
         args=[arg("id"), arg("--resolution", required=True), arg("--revision")])
def resolve(args):
    return {"question": backend().resolve_question(args.id, args.resolution, args.revision).to_dict()}


@command("question", "list", help="List open questions (--all for every question)",
         args=[PROJECT_ARG, arg("--all", action="store_true")])
def list_(args):
    qs = backend().list_questions(project_key(args), "all" if args.all else "open")
    return {"questions": [q.to_dict() for q in qs]}
