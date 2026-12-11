from assay.cli import arg, command
from assay.cli._common import PROJECT_ARG, backend, project_key


@command("question", "open", help="Open a question about a discrepancy or unknown",
         args=[arg("text"), PROJECT_ARG, arg("--source", action="append", default=[]),
               arg("--knowledge", action="append", default=[]),
               arg("--ref", action="append", default=[], dest="refs",
                   help="kind:id[@version][#step][:rel] (repeatable; rel defaults to about)"),
               arg("--evidence", action="append", default=[], help="evidence id to link (repeatable)"),
               arg("--agent-run", help="the agent run this record comes from (subagents only)"),
               arg("--session", help="the session (key or story) the question belongs to; "
                                     "an agent run's own session wins")])
def open_(args):
    svc, project = backend(), project_key(args)
    refs = [svc.parse_ref(project, r) for r in args.refs]
    q = svc.open_question(project, args.text, args.source, args.knowledge, refs, agent_run_id=args.agent_run,
                        evidence_ids=args.evidence, session=args.session)
    return {"question": q.to_dict()}


@command("question", "link", help="Place a question that has no session in a session, so its session page lists it",
         args=[arg("id"), arg("--session", required=True, help="a session key or story, e.g. ACME-W3")])
def link(args):
    return {"question": backend().link_question_session(args.id, args.session).to_dict()}


@command("question", "resolve", help="Resolve a question, optionally linking the knowledge revision that answers it",
         args=[arg("id"), arg("--resolution", required=True), arg("--revision")])
def resolve(args):
    return {"question": backend().resolve_question(args.id, args.resolution, args.revision).to_dict()}


@command("question", "list", help="List open questions (--all for every question)",
         args=[PROJECT_ARG, arg("--all", action="store_true")])
def list_(args):
    qs = backend().list_questions(project_key(args), "all" if args.all else "open")
    return {"questions": [q.to_dict() for q in qs]}
