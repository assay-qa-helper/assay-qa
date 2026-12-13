"""Peekaboo: the driver for native macOS apps (chosen by a live trial: element IDs, verification-first, no shell
tool). Agents use its MCP server; Assay's own CLI uses its command line for what agents must not do themselves."""
from __future__ import annotations

import re
import shutil
import subprocess
import sys

from assay.errors import Invalid

EXE = "peekaboo"
TIMEOUT = 120


def available() -> bool:
    return sys.platform == "darwin" and shutil.which(EXE) is not None


def run(*args: str, capture: bool = True) -> str:
    """Run the Peekaboo CLI; its output only when `capture` (never for commands carrying a secret)."""
    if not available():
        raise Invalid("Peekaboo is not available here (macOS only; brew install openclaw/tap/peekaboo)")
    try:
        proc = subprocess.run([EXE, *args], capture_output=True, text=True, errors="replace", timeout=TIMEOUT)
    except subprocess.TimeoutExpired:
        raise Invalid(f"peekaboo {args[0]} timed out") from None
    if proc.returncode != 0:
        # Only the command name: later arguments may carry a secret, and so may its output when not captured.
        detail = " ".join((proc.stderr or proc.stdout or "").strip().splitlines()[-2:]) if capture else ""
        raise Invalid(f"peekaboo {args[0]} failed" + (f": {detail}" if detail else f" (exit {proc.returncode})"))
    return proc.stdout if capture else ""


def permissions() -> dict | None:
    """What macOS grants the process running Assay (and so Claude Code): Peekaboo's local runtime check. None when
    its output cannot be read (another Peekaboo version): no hint is better than a wrong one."""
    out = run("permissions", "status", "--no-remote")
    found = {}
    for key, name in (("screen_recording", "Screen Recording"), ("accessibility", "Accessibility")):
        m = re.search(rf"{name} \(Required\): (.+)", out)
        if not m:
            return None
        found[key] = m.group(1).strip() == "Granted"
    return found


def permission_hint(app: str) -> str | None:
    try:
        perms = permissions()
    except Invalid:
        return None
    if perms is None:
        return None
    missing = [label for key, label in (("accessibility", "Accessibility"), ("screen_recording", "Screen Recording"))
               if not perms[key]]
    if not missing:
        return None
    where = " and ".join(f"System Settings → Privacy & Security → {m}" for m in missing)
    return (f"app {app}: Peekaboo needs {' and '.join(missing)} for the program running Claude Code; {where}. "
            "For a session started in Terminal, macOS may attribute it to the `claude` program itself: add that "
            "(its path: `command -v claude`, resolved) if allowing Terminal is not enough")


def misnamed_servers() -> list[str]:
    """MCP servers that run Peekaboo under a name without "peekaboo": Assay's gates would not recognise their tools."""
    from assay import plugin_config

    return [name for name, where in plugin_config._mcp_servers()
            if "peekaboo" in where.lower() and "peekaboo" not in name.lower()]


UNCONFIRMED = "did not return an accepted outcome"  # delivered, but Peekaboo could not confirm it (its design)


def type_literal(app_target: str, window: str | None, value: str) -> bool:
    """Type `value` exactly as given into the focused field of `app_target`'s window: in pieces split at backslashes,
    each lone backslash sent escaped, so Peekaboo's escape sequences (\\n, \\e …) never apply. True when Peekaboo
    confirmed every piece, False when it delivered some without confirming. Raises when it refused before typing.
    Nothing it prints is passed on: its output may contain the typed text."""
    if not available():
        raise Invalid("Peekaboo is not available here (macOS only; brew install openclaw/tap/peekaboo)")
    confirmed = True
    for piece in [p for p in re.split(r"(\\)", value) if p]:  # each single backslash on its own
        text = "\\\\" if piece == "\\" else piece
        args = [EXE, "type", "--app", app_target, *(["--window-title", window] if window else []), f"--text={text}"]
        try:
            proc = subprocess.run(args, capture_output=True, text=True, errors="replace", timeout=TIMEOUT)
        except subprocess.TimeoutExpired:
            raise Invalid("peekaboo type timed out") from None
        if proc.returncode == 0:
            continue
        if UNCONFIRMED in (proc.stdout + proc.stderr):
            confirmed = False
            continue
        raise Invalid("peekaboo type was refused before typing (exit "
                      f"{proc.returncode}): pass --window with the window title from your latest see, and focus the "
                      "field first")
    return confirmed
