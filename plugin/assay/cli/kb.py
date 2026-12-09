import json

from assay.cli import arg, command
from assay.cli._common import PROJECT_ARG, backend, project_key, read_text
from assay.errors import Invalid
from assay.models import Citation

CITE = arg("--cite", action="append", default=[], metavar="SOURCE_ID::QUOTE",
           help="exact quote from a source; repeatable")

BASIS = arg("--basis", help="how it is known: documented, answered, observed or inferred (default: from the citations)")
SESSION = arg("--session", help="the session (key or story) this knowledge came from")
DERIVED = arg("--derived-from", action="append", default=[], metavar="REF", help="what it was derived from, e.g. artifact:ACME-D1; repeatable")


def _structured(path):
    if not path:
        return None
    data = json.loads(read_text(path))
    if not isinstance(data, dict):
        raise Invalid("--structured-file must contain a JSON object")
    return data


def _cites(values):
    out = []
    for v in values:
        if "::" not in v:
            raise Invalid("--cite must be SOURCE_ID::exact quote")
        sid, quote = v.split("::", 1)
        out.append(Citation(sid.strip(), quote))
    return out


@command("kb", "propose", help="Propose a knowledge item (status proposed)",
         args=[PROJECT_ARG, arg("--type", required=True), arg("--title", required=True),
               arg("--body-file", required=True), CITE, arg("--area"), arg("--structured-file"), arg("--agent-run", help="the agent run this record comes from (subagents only)"),
               BASIS, SESSION, DERIVED])
def propose(args):
    rev = backend().propose_knowledge(project_key(args), args.type, args.title, read_text(args.body_file),
                                      _cites(args.cite), area=args.area, structured=_structured(args.structured_file),
                                      agent_run_id=args.agent_run, basis=args.basis, session=args.session,
                                      derived_from=args.derived_from)
    return {"revision": rev.to_dict()}


@command("kb", "revise", help="Create a new revision of a knowledge item",
         args=[arg("item"), arg("--base-version", type=int, required=True), arg("--title"), arg("--body-file"), CITE,
               arg("--area"), arg("--structured-file"), arg("--agent-run", help="the agent run this record comes from (subagents only)"),
               BASIS, SESSION, DERIVED, arg("--planned-for", metavar="KEY", help="the story this change is planned for (not shipped yet)"),
               arg("--planned-when", help="when it applies: a flag or a fix version"), arg("--flag", help="the feature flag it is behind"),
               arg("--planned-removal", action="store_true", help="the story removes this rule")])
def revise(args):
    rev = backend().revise_knowledge(args.item, args.base_version, title=args.title,
                                     body=read_text(args.body_file) if args.body_file else None,
                                     citations=_cites(args.cite) if args.cite else None,
                                     structured=_structured(args.structured_file), area=args.area,
                                     agent_run_id=args.agent_run, basis=args.basis, session=args.session,
                                     derived_from=args.derived_from, planned_for=args.planned_for,
                                     planned_when=args.planned_when, planned_flag=args.flag,
                                     planned_removal=args.planned_removal)
    return {"revision": rev.to_dict()}


def _status(status):
    def handler(args):
        return {"revision": backend().revise_knowledge(args.item, args.base_version, status=status).to_dict()}
    return handler


command("kb", "confirm", help="Confirm a knowledge item (user approval required)",
        args=[arg("item"), arg("--base-version", type=int, required=True)])(_status("confirmed"))
command("kb", "dispute", help="Mark a knowledge item disputed",
        args=[arg("item"), arg("--base-version", type=int, required=True)])(_status("disputed"))


@command("kb", "accept", help="Accept a pending proposal as the new confirmed knowledge (user approval required)",
         args=[arg("item"), arg("--version", type=int, required=True), arg("--note"),
               arg("--planned", action="store_true", help="approve a planned revision without making it current yet")])
def accept(args):
    return {"revision": backend().accept_proposal(args.item, args.version, args.note, planned=args.planned).to_dict()}


@command("kb", "activate", help="Make an approved planned revision current, because its story shipped (user approval required)",
         args=[arg("item"), arg("--version", type=int, required=True), arg("--note")])
def activate(args):
    return {"revision": backend().activate_planned(args.item, args.version, args.note).to_dict()}


@command("kb", "reject", help="Reject a pending proposal, with the reason",
         args=[arg("item"), arg("--version", type=int, required=True), arg("--reason", required=True)])
def reject(args):
    return {"revision": backend().reject_proposal(args.item, args.version, args.reason).to_dict()}


@command("kb", "proposals", help="Proposals waiting for a decision on a knowledge item, oldest first", args=[arg("item")])
def proposals(args):
    return {"proposals": [r.to_dict() for r in backend().open_proposals(args.item)]}


@command("kb", "list", help="List current knowledge",
         args=[PROJECT_ARG, arg("--type"), arg("--status"), arg("--area"),
               arg("--for-story", metavar="KEY", help="show the knowledge planned and approved for this story in place of current")])
def list_(args):
    return {"knowledge": [r.to_dict() for r in backend().list_knowledge(project_key(args), args.type, args.status,
                                                                         args.area, for_story=args.for_story)]}


@command("kb", "check", help="Look for duplicate, contradicted and outdated knowledge; saves a kb_check artifact when a session is known",
         args=[PROJECT_ARG, arg("--session", help="the session (key or story) to save the check in"),
               arg("--agent-run", help="the agent run this check comes from (subagents only)")])
def check(args):
    return backend().kb_check(project_key(args), session=args.session, agent_run_id=args.agent_run)


@command("kb", "retire", help="Retire a knowledge item (it leaves current knowledge; its history stays); --into names the item that replaces it",
         args=[arg("item"), arg("--into", metavar="ITEM", help="the knowledge item that replaces it"),
               arg("--note", required=True, help="why it is retired")])
def retire(args):
    return backend().retire_knowledge(args.item, args.into, args.note)


@command("kb", "unretire", help="Bring a retired knowledge item back", args=[arg("item")])
def unretire(args):
    return backend().unretire_knowledge(args.item)


@command("kb", "history", help="All revisions of a knowledge item", args=[arg("item")])
def history(args):
    return {"revisions": [r.to_dict() for r in backend().knowledge_history(args.item)]}


@command("kb", "ingest", help="Store a document (Markdown, text, CSV, HTML, Word) as a source; a folder ingests every one in it",
         args=[arg("path"), PROJECT_ARG, arg("--title"), arg("--origin")])
def ingest(args):
    from pathlib import Path

    from assay.kbimport import ingest_document, ingest_folder

    if Path(args.path).is_dir():
        return ingest_folder(backend(), project_key(args), args.path)
    return {"source": ingest_document(backend(), project_key(args), args.path, args.title, args.origin).to_dict()}


@command("kb", "article", help="Store a tracker knowledge base article (YouTrack article or Confluence page id/URL) as a source; "
                  "--children adds its sub-articles",
         args=[arg("id"), PROJECT_ARG, arg("--children", action="store_true")])
def article(args):
    from assay import connectors

    svc = backend()
    key = project_key(args)
    project = svc.get_project(key)
    if ((project.settings or {}).get("tracker") or {}).get("access") == "mcp":
        raise Invalid("this project reads its tracker through MCP: read the article with the tracker's MCP tools, "
                      "save it verbatim to a Markdown file, then `assay kb ingest FILE --origin <article url>`")
    return connectors.fetch_articles(svc, key, args.id, connectors.for_project(project), args.children)


@command("kb", "import", help="Import a Markdown KB tree (<category>/...md) as proposed knowledge",
         args=[arg("dir"), PROJECT_ARG])
def import_(args):
    from assay.kbimport import import_tree

    return import_tree(backend(), project_key(args), args.dir)
