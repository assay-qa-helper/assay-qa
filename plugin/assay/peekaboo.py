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


def permissions() -> dict:
    """What macOS grants the process running Assay (and so Claude Code): Peekaboo's local runtime check."""
    out = run("permissions", "status", "--no-remote")

    def granted(name):
        m = re.search(rf"{name} \(Required\): (.+)", out)
        return bool(m) and m.group(1).strip() == "Granted"

    return {"screen_recording": granted("Screen Recording"), "accessibility": granted("Accessibility")}


def permission_hint(app: str) -> str | None:
    try:
        perms = permissions()
    except Invalid:
        return None
    missing = [label for key, label in (("accessibility", "Accessibility"), ("screen_recording", "Screen Recording"))
               if not perms[key]]
    if not missing:
        return None
    where = " and ".join(f"System Settings → Privacy & Security → {m}" for m in missing)
    return (f"app {app}: Peekaboo needs {' and '.join(missing)} for the program running Claude Code; {where}. "
            "For a session started in Terminal, macOS may attribute it to the `claude` program itself: add that "
            "(its path: `command -v claude`, resolved) if allowing Terminal is not enough")
