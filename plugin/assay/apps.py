"""Apps of a project: what is tested (a web app, a desktop client, …) and which driver operates it. A project without
`apps` in its settings has one app, `web`, driven by the project's browser_driver: the behaviour before apps existed."""
from __future__ import annotations

import re

from assay.errors import Invalid

DEFAULT_APP = "web"
NAME_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
KINDS = ("web", "desktop")
DRIVERS = {"web": ("mcp", "cli"),
           "desktop": ("cdp", "peekaboo", "flaui")}  # cdp: Electron/WebView2; peekaboo: macOS; flaui: Windows


def validate_app(name: str, entry: dict) -> dict:
    if not isinstance(name, str) or not NAME_RE.match(name):
        raise Invalid(f"app name '{name}': lower-case letters, digits, '-' or '_', starting with a letter")
    if not isinstance(entry, dict):
        raise Invalid(f"app {name} must be a mapping with kind and driver")
    kind = entry.get("kind")
    if kind not in KINDS:
        raise Invalid(f"app {name}: kind must be one of {list(KINDS)}")
    driver = entry.get("driver")
    if driver is not None and driver not in DRIVERS[kind]:
        allowed = list(DRIVERS[kind]) or "none yet (desktop drivers come in a later version)"
        raise Invalid(f"app {name}: driver for a {kind} app must be one of {allowed}")
    return {"kind": kind, "driver": driver, "description": entry.get("description") or ""}


def apps_of(settings: dict | None) -> dict[str, dict]:
    """The project's apps, validated, in their stored order; the implicit `web` app when none are set."""
    settings = settings or {}
    stored = settings.get("apps")
    if not stored:
        return {DEFAULT_APP: {"kind": "web", "driver": None, "description": ""}}  # driven by browser_driver
    if not isinstance(stored, dict):
        raise Invalid("project setting apps must be a mapping of app name to {kind, driver}")
    return {name: validate_app(name, entry) for name, entry in stored.items()}


def default_app(settings: dict | None) -> str:
    """The only app; else the first web app; else the first app."""
    found = apps_of(settings)
    if len(found) == 1:
        return next(iter(found))
    return next((n for n, a in found.items() if a["kind"] == "web"), next(iter(found)))


def tests_using_app(svc, project: str, app: str) -> list[str]:
    """Keys of tests with any version (approved ones included, which runs may still use) that has a step naming `app`."""
    import json

    with svc.db.connect() as conn:
        rows = conn.execute("""select distinct t.key from tests t join projects p on p.id = t.project_id
                               join test_versions v on v.test_id = t.id
                               where p.key = %s and v.steps @> %s::jsonb order by t.key""",
                            (project, json.dumps([{"app": app}]))).fetchall()
    return [r["key"] for r in rows]


def effective_driver(cfg: dict, settings: dict | None, app: str) -> str | None:
    """A web app: the personal browser_driver first (as before apps existed), then the app's driver, then the project's
    browser_driver. A desktop app: its own driver (none exist yet)."""
    entry = apps_of(settings).get(app)
    if entry is None:
        return None
    if entry["kind"] == "web":
        return cfg.get("browser_driver") or entry["driver"] or (settings or {}).get("browser_driver")
    return entry["driver"]


OS_NAMES = {"macos": "macOS", "windows": "Windows", "linux": "Linux"}
MACHINE_WORDS = {"local": "the tester's computer", "playwright-server": "a Playwright server",
                 "cdp": "a browser or app over CDP", "docker": "a Docker container"}
DRIVER_NAMES = {"mcp": "Playwright MCP", "cli": "Playwright CLI", "cdp": "CDP", "peekaboo": "Peekaboo",
                "flaui": "FlaUI"}


def where_lines(run_apps: dict | None) -> list[str]:
    """One line per app a run used, saying where it was: `web: https://… · macOS · Playwright MCP`. The address is
    the environment's for that app; the system is named for an app on the tester's own computer, otherwise the kind
    of machine. Runs from before addresses were recorded say only the machine and the driver."""
    lines = []
    for app, a in sorted((run_apps or {}).items()):
        a = a or {}
        address = a.get("url") or ", ".join(f"{k} {a[k]}" for k in ("build", "server") if a.get(k))
        place = OS_NAMES.get(a.get("os")) or MACHINE_WORDS.get(a.get("machine_kind"), a.get("machine_kind"))
        driver = DRIVER_NAMES.get(a.get("driver"), a.get("driver"))
        lines.append(f"{app}: " + " · ".join(str(x) for x in (address, place, driver) if x))
    return lines

