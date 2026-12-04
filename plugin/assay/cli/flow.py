import shutil
import subprocess
import sys

from assay import config, dispatch, paths, route as routing
from assay.cli import arg, command
from assay.cli._common import PROJECT_ARG, backend, project_key
from assay.errors import Invalid, QAError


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


@command("dispatch", "start", help="Build a subagent prompt and mark the agent active",
         args=[arg("agent"), arg("key"), PROJECT_ARG, arg("--mode"), arg("--param", action="append", default=[])])
def start(args):
    svc = backend()
    params = _params(args.param)
    if args.mode == "pr":  # a pull-request check is about the pull request only: no story session needed
        if not params.get("change"):
            raise Invalid("a pr check needs --param change=<pull request URL, number or branch>")
    else:
        svc.get_session(args.key)
    project = project_key(args)
    return dispatch.build(args.agent, args.key, project, args.mode, params,
                          project_agents=(svc.get_project(project).settings or {}).get("agents"),
                          personal_agents=config.load().get("agents"))


@command("dispatch", "done", help="Clear the active-agent marker after the subagent returned",
         args=[arg("agent"), arg("key")])
def done(args):
    m = dispatch.read_marker(max_age_h=10 ** 6)
    if m and (m.get("agent"), m.get("key")) != (args.agent, args.key):
        raise Invalid(f"the active agent is {m.get('agent')} for {m.get('key')}")
    return {"cleared": dispatch.clear_marker()}


@command("dispatch", "status", help="Show the active subagent, if any")
def status(args):
    return {"active": dispatch.read_marker()}


@command("dispatch", "abort", help="Clear a stale active-agent marker after a crash")
def abort(args):
    return {"cleared": dispatch.clear_marker()}


def _driver_available(driver):
    if driver == "cli":
        exe = shutil.which("playwright-cli")
        if not exe:
            return False
        try:
            return subprocess.run([exe, "--version"], capture_output=True, timeout=20).returncode == 0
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
    if opts:
        result = plugin_config.apply(opts, backend)
        plugin_config.remember_options(opts)
    return {"plugin_config": result}


@command("setup", "check", help="Report what is set up and what is missing")
def check(args):
    cfg = config.load()
    out = {"python": sys.version.split()[0], "venv": paths.venv_dir().is_dir(), "database": "ok",
           "project": cfg.get("active_project"), "tracker": "not_configured",
           "browser_driver": cfg.get("browser_driver"), "driver_available": False, "hints": []}
    hints = out["hints"]
    try:
        svc = backend()
    except QAError as exc:
        out["database"] = f"error: {exc.message}"
        hints.append("database: run /assay:setup")
        return out
    if not out["project"]:
        hints.append("project: assay project create KEY --name NAME, then assay project use KEY")
    else:
        settings = svc.get_project(out["project"]).settings
        out["browser_driver"] = out["browser_driver"] or settings.get("browser_driver")
        tracker = settings.get("tracker") or {}
        if tracker.get("type") and tracker.get("access") == "mcp":
            out["tracker"] = "mcp"
            hints.append(f"tracker: {tracker['type']} through its MCP server; check that /mcp lists it as connected")
        elif tracker.get("type"):
            alias = tracker.get("token_alias") or "youtrack"
            out["tracker"] = "ok" if config.secret(alias) else "missing_token"
            from assay import plugin_config

            if out["tracker"] == "missing_token" and plugin_config.tracker_mcp_available(tracker["type"]):
                out["tracker"] = "mcp_available"  # Claude Code already reaches the tracker: no token needed
                hints.append(f"tracker: Claude Code has the {tracker['type']} MCP server; use it instead of a token: "
                             f"assay project set {out['project']} tracker.access mcp --base-version N")
            elif out["tracker"] == "missing_token":
                hints.append(f"tracker token: assay secret set {alias} (paste the token on stdin)")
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
    return out
