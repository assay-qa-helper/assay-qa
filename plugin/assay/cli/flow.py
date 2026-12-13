import re
import shlex
import shutil
import subprocess
import sys
import sysconfig
import uuid

from assay import agent_bindings, config, dispatch, paths, route as routing, secrets, trackers
from assay.cli import arg, command
from assay.cli._common import PROJECT_ARG, backend, project_key
from assay.errors import Invalid, NotFound, QAError


@command("route", "", help="Detect intent and story key from a user message", args=[arg("message")])
def route(args):
    return routing.route(args.message)


def _params(values):
    out = {}
    for v in values:
        if "=" not in v:
            raise Invalid(f"--param expects k=v, got '{v}'")
        k, val = v.split("=", 1)
        out[k] = val
    return out


def _browser_driver(svc, project):
    """The default app's driver as `assay setup check` resolves it: personal config, then the app's, then the
    project's browser_driver."""
    from assay import apps

    settings = svc.get_project(project).settings or {}
    return apps.effective_driver(config.load(), settings, apps.default_app(settings))


_PR_URL = re.compile(r"^https?://github\.com/([^/\s]+)/([^/\s]+)/pull/(\d+)(?:[/?#].*)?$")


def pr_subject(change: str, repo: str | None) -> str:
    """The pull request's subject as sessions know it: <owner>/<name>#<n>; a branch stays as given."""
    change = change.strip()
    m = _PR_URL.match(change)
    if m:
        return f"{m[1]}/{m[2]}#{m[3]}"
    if repo and change.isdigit():
        return f"{repo}#{change}"
    return change


def _dispatch_session(svc, args, project, params):
    """The session key a dispatched run belongs to (None for a survey with nothing to hang a session on)."""
    if args.mode == "pr":  # a pull-request check is about the pull request only: no story session needed
        if not params.get("change"):
            raise Invalid("a pr check needs --param change=<pull request URL, number or branch>")
        return svc.open_session(project, pr_subject(params["change"], params.get("repo")), flow="pr", mode="pr", subject_kind="pr").key
    if args.agent == "test-reviewer" and args.mode == "pairs":  # about the project's marks, not a story: no session
        return None
    ref = args.key
    if args.agent == "explorer" and args.mode == "survey":
        try:  # an exploration's own session, which for a story's exploration is the story's
            ref = svc.get_exploration(params.get("exploration_id") or args.key).session or args.key
        except (Invalid, NotFound):
            pass
    try:
        session = svc.get_session(ref, project)
        if session.lifecycle != "open":
            if session.subject_kind == "story" and session.lifecycle == "closed":
                # A story keeps one session for its life: session init reopens it; --new would make a second.
                how = f"reopen it with: assay session init {shlex.quote(session.subject_ref)} --flow <flow> --mode <mode>"
            else:
                how = f"start a new one with: assay session init {shlex.quote(args.key)} --new --flow <flow> --mode <mode>"
            raise Invalid(f"{args.key}'s newest session {session.key} is {session.lifecycle}; {how}")
        return session.key
    except NotFound:
        if not (args.agent == "explorer" and args.mode == "survey"):
            raise
        if not params.get("exploration_id"):
            return None
        return svc.open_session(project, params["exploration_id"], flow="exploration", mode="survey",
                                subject_kind="exploration").key


@command("dispatch", "start", help="Record a new agent run and build the subagent prompt for it",
         args=[arg("agent"), arg("key"), PROJECT_ARG, arg("--mode"), arg("--param", action="append", default=[])])
def start(args):
    svc = backend()
    params = _params(args.param)
    project = project_key(args)
    settings = dict(project_agents=(svc.get_project(project).settings or {}).get("agents"),
                    personal_agents=config.load().get("agents"))
    # Validate everything before a record exists: a refused dispatch leaves no run behind.
    dispatch.build(args.agent, args.key, project, args.mode, params, agent_run_id="-", **settings)
    session_key = _dispatch_session(svc, args, project, params)
    run_id = str(uuid.uuid4())
    browser = None
    if args.agent in ("explorer", "test-executor"):
        browser = "mcp" if _browser_driver(svc, project) == "mcp" else f"cli:assay-{run_id[:8]}"
    run = svc.start_agent_run(project, args.agent, args.key, args.mode, session_key, browser, run_id=run_id)
    session_name = browser.split(":", 1)[1] if browser and browser.startswith("cli:") else None
    return dispatch.build(args.agent, args.key, project, args.mode, params, agent_run_id=str(run.id),
                          browser_session=session_name, **settings)


@command("dispatch", "bind", help="Show the agent run bound to this subagent (its first command)",
         args=[arg("agent_run_id")])
def bind(args):
    run = backend().get_agent_run(args.agent_run_id)
    if not run.claude_agent_id:
        raise Invalid(f"agent run {run.id} is not bound yet: run this as the subagent's first command, "
                      "from inside the subagent")
    return {"agent_run": run.to_dict()}


@command("dispatch", "done", help="Mark an agent run done after the subagent returned (id, or legacy: agent key)",
         args=[arg("agent"), arg("key", nargs="?"), PROJECT_ARG])
def done(args):
    svc = backend()
    run_id = args.agent
    if args.key:  # legacy form: dispatch done <agent> <key>
        project = getattr(args, "project", None) or config.load().get("active_project")
        matches = svc.find_running(args.agent, args.key, project)
        if not matches:
            raise NotFound(f"no running {args.agent} for {args.key}; list runs with: assay dispatch status")
        if len(matches) > 1:
            raise Invalid(f"{len(matches)} {args.agent} runs are running for {args.key}: "
                          + ", ".join(str(m.id) for m in matches) + "; finish one with: assay dispatch done <id>")
        run_id = matches[0].id
    return _finish(svc, run_id, "done")


def _finish(svc, run_id, status):
    """Finish a run and drop its bindings and legacy marker. A run that is already finished still has its
    bindings and marker removed, and is reported as already finished rather than refused."""
    try:
        run = svc.finish_agent_run(run_id, status)
        already = None
    except Invalid:
        run = svc.get_agent_run(run_id)
        if run.status == "running":
            raise
        already = run.status
    agent_bindings.remove_for_run(str(run.id))
    dispatch.clear_marker_for_run(str(run.id))
    out = {"agent_run": run.to_dict()}
    if already:
        out["note"] = f"agent run {run.id} was already {already}; its agent bindings were removed"
    return out


@command("dispatch", "status", help="List the running agents of the project, with stale ones flagged",
         args=[PROJECT_ARG])
def status(args):
    return {"agent_runs": [r.to_dict() for r in backend().list_agent_runs(project_key(args))]}


@command("dispatch", "list", help="List the project's agent runs", args=[PROJECT_ARG, arg("--status", default="running")])
def list_runs(args):
    st = None if args.status == "all" else args.status
    return {"agent_runs": [r.to_dict() for r in backend().list_agent_runs(project_key(args), st)]}


@command("dispatch", "abort", help="Abort an agent run by id (with no id: only list the stale runs)",
         args=[arg("agent_run_id", nargs="?"), PROJECT_ARG])
def abort(args):
    svc = backend()
    if not args.agent_run_id:
        stale = [r.to_dict() for r in svc.list_agent_runs(project_key(args)) if r.stale]
        return {"aborted": [], "stale": stale, "hint": "abort one with: assay dispatch abort <agent_run_id>"}
    return _finish(svc, args.agent_run_id, "aborted")


def _driver_available(driver):
    if driver == "flaui":
        from assay import winui

        return winui.available()
    if driver == "peekaboo":
        from assay import peekaboo

        return peekaboo.available()
    if driver in ("cli", "cdp"):  # cdp: desktop apps through playwright-cli
        from assay import procs

        exe = procs.cli("playwright-cli")
        if not exe:
            return False
        try:
            return subprocess.run([*exe, "--version"], capture_output=True, timeout=20).returncode == 0
        except (OSError, subprocess.SubprocessError):
            return False
    if driver == "mcp":
        from pathlib import Path
        candidates = [Path.home() / ".claude.json", Path.cwd() / ".mcp.json",
                      Path.home() / ".claude" / "settings.json", Path.home() / ".claude" / "plugins"]
        for c in candidates:
            try:
                if c.is_file() and "playwright" in c.read_text(errors="ignore").lower():
                    return True
                if c.is_dir() and any("playwright" in p.name.lower() for p in c.rglob("*") if p.is_dir()):
                    return True
            except OSError:
                continue
        return False
    return False


@command("setup", "finish", help="Mark the install as complete and apply the plugin's install settings")
def finish(args):
    import os

    from assay import plugin_config

    plugin_config.write_stamp()
    plugin_config.clear_failure()
    opts = plugin_config.current_options(os.environ)
    result = None
    # Answers already applied (or already decided with `setup reuse`) are not asked about again after an upgrade.
    if opts and plugin_config.options_changed(opts):
        result = plugin_config.apply(opts, backend)
        plugin_config.remember_options(opts)
    return {"plugin_config": result}


@command("setup", "reuse", help="Decide install answers that differ from your saved settings: keep or replace them",
         args=[arg("--keep", action="store_true", help="Keep the saved settings and drop the install answers"),
               arg("--replace", action="store_true",
                   help="Apply the install answers (a copy of the saved settings goes to ~/.assay/backups first)")])
def reuse(args):
    import os

    from assay import plugin_config
    from assay.errors import Invalid

    if args.keep == args.replace:
        raise Invalid("choose exactly one of --keep or --replace")
    return plugin_config.reuse("keep" if args.keep else "replace", os.environ, backend)


def _local_db(cfg: dict) -> bool:
    return not cfg.get("database_url")


def _platform() -> str:
    return {"darwin": "macos", "win32": "windows"}.get(sys.platform, "linux")


@command("setup", "check", help="Report what is set up and what is missing")
def check(args):
    import platform

    cfg = config.load()
    out = {"python": sys.version.split()[0], "platform": _platform(), "venv": paths.venv_dir().is_dir(),
           "database": "ok", "project": cfg.get("active_project"), "tracker": "not_configured",
           "browser_driver": cfg.get("browser_driver"), "driver_available": False, "hints": []}
    hints = out["hints"]
    # the interpreter's own build, not platform.machine(): under x64 emulation that names the hardware (ARM64)
    if out["platform"] == "windows" and sysconfig.get_platform().lower().endswith(("arm64", "aarch64")) \
            and _local_db(cfg):
        hints.append("Assay's Python is ARM64; the local database needs x64 Python 3.12 (run /assay:setup again, "
                     "or set database_url to another Postgres)")
    try:
        from assay import launcher

        if (command := launcher.hint()):
            hints.append(command)
    except Exception:  # never fail the check over the terminal command
        pass
    try:
        svc = backend()
    except QAError as exc:
        out["database"] = f"error: {exc.message}"
        hints.append("database: run /assay:setup")
        return out
    from assay import plugin_config

    existing = plugin_config.existing_install(svc)
    if existing:
        out["existing_install"] = existing
    pending = plugin_config.pending_changes()
    if pending:
        out["pending_changes"] = pending
        hints.append("install answers differ from your saved settings: ask the user, then "
                     "assay setup reuse --keep or assay setup reuse --replace")
    if not out["project"]:
        hints.append("project: assay project create KEY --name NAME, then assay project use KEY")
    else:
        settings = svc.get_project(out["project"]).settings
        from assay import apps

        out["browser_driver"] = apps.effective_driver(cfg, settings, apps.default_app(settings))
        out["apps"] = []
        peekaboo_checked = flaui_checked = False
        for name, entry in apps.apps_of(settings).items():
            driver = apps.effective_driver(cfg, settings, name)
            out["apps"].append({"name": name, "kind": entry["kind"], "driver": driver,
                                "driver_available": bool(driver) and _driver_available(driver),
                                "machines": {e: config.machine_for(out["project"], e, name)
                                             for e in sorted((settings or {}).get("environments") or {})}})
            if entry["kind"] == "desktop" and not driver:
                hints.append(f"app {name}: set its driver to drive it (assay app set {name} --driver cdp for an "
                             "Electron or WebView2 app)")
            if driver == "peekaboo" and out["apps"][-1]["driver_available"] and not peekaboo_checked:
                from assay import peekaboo

                peekaboo_checked = True
                hint = peekaboo.permission_hint(name)
                if hint:
                    hints.append(hint)
                for server in peekaboo.misnamed_servers():
                    hints.append(f"the MCP server {server} runs Peekaboo: add it again named peekaboo (claude mcp "
                                 f"remove {server}; claude mcp add peekaboo -- peekaboo mcp), so Assay's gates "
                                 "recognise its tools")
            if driver == "flaui" and not flaui_checked:
                from assay import winui

                flaui_checked = True
                hint = winui.setup_hint(name)
                if hint:
                    hints.append(hint)
            for env_name, machine in out["apps"][-1]["machines"].items():
                if machine != "local" and driver == "mcp":
                    hints.append(f"app {name} on {env_name} runs on {machine}: that needs the Playwright CLI driver "
                                 "(assay config set browser_driver cli)")
        from assay import integrations

        tm = settings.get("test_management")
        if isinstance(tm, dict) and tm.get("tool"):
            integrations.remember_tm_server(settings)  # the publish gate knows the project's server on this machine
            out["test_management"] = integrations.status_line(tm)
        tracker = settings.get("tracker") or {}
        if tracker.get("type") and tracker.get("access") == "mcp":
            out["tracker"] = "mcp"
            hints.append(f"tracker: {tracker['type']} through its MCP server; check that /mcp lists it as connected")
            if tracker["type"] in integrations.mapped_tracker_types():
                # a tracker with a catalog map: say which server Claude Code has, and what it can do
                out["tracker_server"] = integrations.status_line(tracker, "trackers")
            ttype = trackers.for_settings({"tracker": tracker})
            unsupported = ttype.mcp_unsupported(tracker) if ttype and ttype.mcp_unsupported else None
            if unsupported:
                hints.append(unsupported)
        elif tracker.get("type"):
            ttype = trackers.for_settings({"tracker": tracker})
            alias = tracker.get("token_alias") or (ttype.default_token_alias if ttype else "youtrack")
            out["tracker"] = "ok" if secrets.provider().get(alias) else "missing_token"
            from assay import plugin_config

            if out["tracker"] == "missing_token" and plugin_config.tracker_mcp_available(tracker["type"]):
                out["tracker"] = "mcp_available"  # Claude Code already reaches the tracker: no token needed
                hints.append(f"tracker: Claude Code has the {tracker['type']} MCP server; use it instead of a token: "
                             f"assay project set {out['project']} tracker.access mcp --base-version N")
            elif out["tracker"] == "missing_token":
                hints.append(f"tracker token: assay secret set {alias} (paste the token on stdin)")
            if tracker["type"] == "gitlab" and not tracker.get("default_repo"):
                hints.append("tracker: `#12` and bug filing need tracker.default_repo "
                             f"(assay project set {out['project']} tracker.default_repo group/project --base-version N)")
        else:
            hints.append("tracker: assay project set KEY tracker.type youtrack, tracker.base_url, tracker.token_alias")
    if not out["browser_driver"]:
        hints.append("browser_driver: choose mcp (Playwright MCP plugin) or cli (playwright-cli): "
                     "assay project set KEY browser_driver mcp|cli or assay config set browser_driver mcp|cli")
    else:
        out["driver_available"] = _driver_available(out["browser_driver"])
        if not out["driver_available"]:
            hints.append("mcp: install the Playwright plugin in Claude Code (/plugin install playwright)"
                         if out["browser_driver"] == "mcp" else
                         "cli: npm install -g @playwright/cli@latest, then playwright-cli install-browser")
    if out["browser_driver"] == "mcp" or any(a["driver"] == "mcp" for a in out.get("apps") or []):
        from assay import mcp_secrets

        mcp_secrets.write()  # it must exist before Claude Code passes its path: Playwright MCP does not start without it
        out["playwright_mcp_secrets"] = "ok" if mcp_secrets.configured() else "not_configured"
        if out["playwright_mcp_secrets"] != "ok":
            hints.append(f"playwright_mcp: so the MCP driver can log in by itself, add  \"env\": "
                         f"{{\"{mcp_secrets.ENV}\": \"{mcp_secrets.path().as_posix()}\"}}  to ~/.claude/settings.json "
                         "(merge it into an existing env block), then start a new Claude Code session; Assay keeps "
                         "that file up to date from your stored credentials")
    return out
