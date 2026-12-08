import json
from pathlib import Path

from assay.cli import arg, command
from assay.cli._common import PROJECT_ARG, backend, project_key, read_text
from assay.errors import Invalid


def _data(path: str | None) -> dict | None:
    if path is None:
        return None
    try:
        text = path.strip() if path.strip().startswith("{") else None
        data = json.loads(text if text is not None else read_text(path))
    except json.JSONDecodeError as exc:
        raise Invalid(f"{path} is not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise Invalid(f"{path} must contain a JSON object")
    return data


@command("artifact", "save", help="Save a document: a new artifact (--session and --kind) or a new version "
                                  "(--artifact KEY); the same content again saves nothing",
         args=[PROJECT_ARG, arg("--session"), arg("--kind"), arg("--artifact"), arg("--title", help="required for a new artifact; a new version keeps the latest title by default"),
               arg("--file", required=True, help="Markdown body ('-' for stdin)"),
               arg("--data", help="a JSON file, or inline JSON starting with { (an object: structured data, e.g. findings)"),
               arg("--ref", action="append", default=[], help="kind:id[@version][#step][:rel], repeatable"),
               arg("--agent-run", help="agent run id")])
def save(args):
    svc, project = backend(), project_key(args)
    body, data = read_text(args.file), _data(args.data)
    title = args.title
    if not title or not title.strip():
        if not args.artifact:
            raise Invalid("a new artifact needs --title")
        title = svc.get_artifact(args.artifact)[1].title
    refs = [svc.parse_ref(project, text) for text in args.ref]
    art, unchanged = svc.save_artifact(project, session=args.session, kind=args.kind, artifact=args.artifact,
                                       title=title, body_md=body, data=data, refs=refs,
                                       agent_run_id=args.agent_run)
    return {"artifact": art.to_dict(), "version": art.latest.version, "unchanged": unchanged}


def _summary(art) -> dict:
    """An artifact without any body: what a list or the head of a `show` needs."""
    return {"key": art.key, "kind": art.kind, "project": art.project_key, "session": art.session_key,
            "title": art.latest.title, "version": art.latest.version, "status": art.latest.status,
            "approved_version": art.approved_version}


@command("artifact", "show", help="Show an artifact's newest (or a given) version", args=[arg("key"), arg("--version", type=int)])
def show(args):
    art, version = backend().get_artifact(args.key, args.version)
    return {"artifact": _summary(art), "version": version.to_dict()}


@command("artifact", "history", help="Every version of an artifact", args=[arg("key")])
def history(args):
    return {"versions": [v.to_dict() for v in backend().artifact_history(args.key)]}


@command("artifact", "list", help="Artifacts of a project, optionally of one session or kind",
         args=[PROJECT_ARG, arg("--session"), arg("--kind")])
def list_(args):
    return {"artifacts": [_summary(a) for a in backend().list_artifacts(project_key(args), args.session, args.kind)]}


@command("artifact", "approve", help="Approve a version (main session only); an earlier approved one is superseded",
         args=[arg("key"), arg("--version", type=int, required=True), arg("--note")])
def approve(args):
    art = backend().approve_artifact(args.key, args.version, args.note)
    return {"artifact": art.to_dict(), "note": args.note}


@command("artifact", "posted", help="Record that a version was posted; the file must be that version's text exactly",
         args=[arg("key"), arg("--version", type=int, required=True), arg("--file", required=True),
               arg("--target", required=True, help="owner/name#n or a tracker key"), arg("--url")])
def posted(args):
    return {"post": backend().record_post(args.key, args.version, Path(args.file), args.target, args.url)}


@command("artifact", "import-drafts", help="Import PR comment drafts from the temp folder as pr_check artifacts",
         args=[PROJECT_ARG, arg("--assign", action="append", default=[], help="FILE=owner/name#n, repeatable"),
               arg("--skip", action="append", default=[], help="a draft file name to ignore from now on, repeatable"),
               arg("--dry-run", action="store_true")])
def import_drafts(args):
    assign = {}
    for item in args.assign:
        name, sep, ref = item.partition("=")
        if not sep or not name or not ref:
            raise Invalid(f"--assign expects FILE=owner/name#n, not '{item}'")
        assign[name] = ref
    return backend().import_pr_drafts(project_key(args), assign, set(args.skip), args.dry_run)
