from assay import browser_state
from assay.cli import arg, command
from assay.cli._common import PROJECT_ARG, backend, project_key


@command("role", "list", help="Roles of the project with their saved browser session per environment", args=[PROJECT_ARG])
def list_(args):
    key = project_key(args)
    settings = backend().get_project(key).settings or {}
    envs = sorted((settings.get("environments") or {}).keys())
    roles = []
    for name, info in sorted((settings.get("roles") or {}).items()):
        info = info if isinstance(info, dict) else {}
        roles.append({"name": name, "description": info.get("description", ""), "login_url": info.get("login_url"),
                      "sessions": {e: browser_state.status(key, e, name) for e in envs}})
    return {"roles": roles}


@command("role", "state-path", help="Where the browser driver saves and loads this role's session (never its content)",
         args=[arg("role"), arg("--env", required=True), PROJECT_ARG])
def state_path(args):
    return {"path": str(browser_state.state_file(project_key(args), args.env, args.role))}


@command("role", "forget", help="Delete a role's saved browser session (user decision)",
         args=[arg("role"), arg("--env", required=True), PROJECT_ARG])
def forget(args):
    return {"forgotten": browser_state.forget(project_key(args), args.env, args.role)}
