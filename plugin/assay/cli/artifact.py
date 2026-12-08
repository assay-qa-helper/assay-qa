import json

from assay.cli import arg, command
from assay.cli._common import PROJECT_ARG, backend, project_key, read_text
from assay.errors import Invalid


def _data(path: str | None) -> dict | None:
    if path is None:
        return None
    try:
        data = json.loads(read_text(path))
    except json.JSONDecodeError as exc:
        raise Invalid(f"{path} is not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise Invalid(f"{path} must contain a JSON object")
    return data


@command("artifact", "save", help="Save a document: a new artifact (--session and --kind) or a new version "
                                  "(--artifact KEY); the same content again saves nothing",
         args=[PROJECT_ARG, arg("--session"), arg("--kind"), arg("--artifact"), arg("--title", required=True),
               arg("--file", required=True, help="Markdown body ('-' for stdin)"),
               arg("--data", help="JSON file holding an object (structured data, e.g. findings)"),
               arg("--ref", action="append", default=[], help="kind:id[@version][#step][:rel], repeatable"),
               arg("--agent-run", help="agent run id")])
def save(args):
    svc, project = backend(), project_key(args)
    body, data = read_text(args.file), _data(args.data)
    refs = [svc.parse_ref(project, text) for text in args.ref]
    art, unchanged = svc.save_artifact(project, session=args.session, kind=args.kind, artifact=args.artifact,
                                       title=args.title, body_md=body, data=data, refs=refs,
                                       agent_run_id=args.agent_run)
    return {"artifact": art.to_dict(), "version": art.latest.version, "unchanged": unchanged}


@command("artifact", "show", help="Show an artifact's newest (or a given) version", args=[arg("key"), arg("--version", type=int)])
def show(args):
    art, version = backend().get_artifact(args.key, args.version)
    return {"artifact": art.to_dict(), "version": version.to_dict()}


@command("artifact", "history", help="Every version of an artifact", args=[arg("key")])
def history(args):
    return {"versions": [v.to_dict() for v in backend().artifact_history(args.key)]}


@command("artifact", "list", help="Artifacts of a project, optionally of one session or kind",
         args=[PROJECT_ARG, arg("--session"), arg("--kind")])
def list_(args):
    return {"artifacts": [a.to_dict() for a in backend().list_artifacts(project_key(args), args.session, args.kind)]}


@command("artifact", "approve", help="Approve a version (main session only); an earlier approved one is superseded",
         args=[arg("key"), arg("--version", type=int, required=True), arg("--note")])
def approve(args):
    art = backend().approve_artifact(args.key, args.version, args.note)
    return {"artifact": art.to_dict(), "note": args.note}
