"""assay browser open/close: the Playwright CLI session for one app of an environment, made the way this user's machine
for that app needs (local config), so agents never need to know where an app runs."""
from assay import apps, browser_sessions, config
from assay.cli import arg, command
from assay.cli._common import PROJECT_ARG, backend, project_key


def machine_of(project: str, env: str, app: str) -> tuple[str, dict | None]:
    name = config.machine_for(project, env, app)
    return name, (None if name == "local" else config.machines().get(name))


@command("browser", "open", help="Open the Playwright CLI session for an app of an environment, on your machine for it",
         args=[arg("--session", required=True), arg("--env", required=True), arg("--app"),
               arg("--headed", action="store_true"), PROJECT_ARG])
def open_(args):
    svc, key = backend(), project_key(args)
    settings = svc.get_project(key).settings or {}
    app = args.app or apps.default_app(settings)
    name, machine = machine_of(key, args.env, app)
    if name != "local" and machine is None:
        from assay.errors import NotFound

        raise NotFound(f"machine {name} (set for {args.env}/{app}) is not in your machines; see assay machine list")
    info = svc.environment_info(key, args.env, app)
    if apps.apps_of(settings)[app]["kind"] == "desktop":
        driver = apps.effective_driver(config.load(), settings, app)
        if driver == "flaui":
            return browser_sessions.open_flaui(args.session, app, name, info.get("build"))
        if driver == "peekaboo":
            return browser_sessions.open_peekaboo(args.session, app, name, info.get("build"))
        return browser_sessions.open_desktop(args.session, app, name, machine, info.get("build"))
    if apps.effective_driver(config.load(), settings, app) == "mcp":
        from assay.errors import Invalid

        raise Invalid(f"{app} uses the Playwright MCP driver, which has its own browser and no Assay session: open "
                      f"{info.get('url')} with browser_navigate; to log in, type the name from `assay secret name "
                      "<alias> --field <field>` and the MCP types the value")
    return browser_sessions.open_session(args.session, app, name, machine, info.get("url"), args.headed)


@command("browser", "close", help="Close a session Assay opened, or detach from one it attached to",
         args=[arg("--session", required=True)])
def close(args):
    return browser_sessions.close_session(args.session)
