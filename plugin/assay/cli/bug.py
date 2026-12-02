import json

from assay import connectors
from assay.cli import arg, command
from assay.cli._common import PROJECT_ARG, backend, project_key, read_text
from assay.errors import Invalid


def _bug_project(project) -> str:
    return ((project.settings or {}).get("bugs") or {}).get("project") or project.key


@command("bug", "fields", help="Fields of the tracker's bug type (required ones and allowed values) to fill before "
                               "creating a bug",
         args=[arg("--type", default="Bug", help="issue type name (default Bug)"), PROJECT_ARG])
def fields(args):
    svc = backend()
    project = svc.get_project(project_key(args))
    conn = connectors.for_project(project)
    if not hasattr(conn, "bug_fields"):
        raise Invalid("listing bug fields is not supported for this tracker; ask the user which fields to set")
    return {"fields": conn.bug_fields(_bug_project(project), args.type)}


@command("bug", "create", help="Create an approved bug in the tracker from a JSON draft (main session only)",
         args=[arg("--file", required=True), PROJECT_ARG])
def create(args):
    draft = json.loads(read_text(args.file))
    for field in ("summary", "description"):
        if not str(draft.get(field) or "").strip():
            raise Invalid(f"the bug draft needs a {field}")
    svc = backend()
    project = svc.get_project(project_key(args))
    conn = connectors.for_project(project)
    tracker_project = draft.get("project") or _bug_project(project)
    links = [(l["type"], l["key"]) for l in draft.get("links") or []]
    key = conn.create_issue(tracker_project, draft["summary"], draft["description"],
                            fields=draft.get("fields") or {}, links=links, attachments=draft.get("attachments") or [])
    return {"key": key}
