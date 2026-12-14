"""Step evidence captured by Assay itself from a Playwright CLI browser session, so the agent only acts and judges.

`assay run step … --capture --session S` calls `capture_step`: it takes the step's screenshot and network list, the
page HTML when `evidence.steps` is `full` or the step failed, and on a failure also the page snapshot and console
errors. The agent's verdict is never decided here: the files only document the state the agent already judged.
"""
from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path

from assay import network, paths, procs
from assay.errors import Invalid

DRIVER = "playwright-cli"
TIMEOUT = 60
# Step statuses with nothing on screen to capture: the step was not performed.
NOT_PERFORMED = ("skipped", "missing_prerequisite")


@dataclass(frozen=True)
class Captured:
    path: Path
    kind: str
    label: str


def step_dir(run_id) -> Path:
    return paths.tmp_dir() / str(run_id)


def _run(cmd: list[str], session: str, args: list[str], stdout_file: Path | None = None) -> bool:
    try:
        if stdout_file is not None:
            with open(stdout_file, "w", encoding="utf-8") as out:
                proc = subprocess.run([*cmd, f"-s={session}", *args], stdout=out, stderr=subprocess.DEVNULL,
                                      timeout=TIMEOUT, check=False)
        else:
            proc = subprocess.run([*cmd, f"-s={session}", *args], stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL, timeout=TIMEOUT, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return proc.returncode == 0


def capture_step(run_id, session: str, step: int, status: str, label: str, settings: dict) -> tuple[list[Captured], list[str]]:
    """Capture one step's evidence. Returns the files to attach and what could not be captured. A passed step without
    its screenshot is refused (Invalid); a failing step keeps whatever could be captured."""
    if status in NOT_PERFORMED:
        return [], []
    exe = procs.cli(DRIVER)
    if not exe:
        raise Invalid(f"{DRIVER} is not on PATH; --capture needs the Playwright CLI driver "
                      "(npm install -g @playwright/cli@latest)")
    failing = status != "passed"
    full = failing or (settings.get("steps") or "light") == "full"
    d = step_dir(run_id)
    (d / "net").mkdir(parents=True, exist_ok=True)
    nn = f"{step:02d}"
    what = f"step {step}: {label}" if label else f"step {step}"
    got: list[Captured] = []
    missing: list[str] = []

    shot = d / f"step-{nn}.png"
    if _run(exe, session, ["screenshot", f"--filename={shot}"]) and shot.is_file():
        got.append(Captured(shot, "screenshot", what))
    elif not failing:
        raise Invalid(f"could not take the screenshot for step {step} from browser session {session}: is the session "
                      f"open ({DRIVER} -s={session} snapshot)? The step was not recorded.")
    else:
        missing.append("screenshot")

    if (settings.get("network") or "full") != "off":
        # The list is redirected, never printed, and stays raw: `assay run network` redacts and attaches it at the end.
        if not _run(exe, session, ["requests", "--all"], stdout_file=d / "net" / f"step-{nn}.txt"):
            missing.append("network list")
        else:
            # Details and bodies of the requests new since the last step, now: a browser drops a response body once
            # the page has moved on, so the end of the run is too late for most of them. Files stay raw and unread.
            try:
                network.fetch_with_cli(d / "net", session)
            except Invalid:
                missing.append("network details")

    if full:
        html = d / f"step-{nn}.html"
        if _run(exe, session, ["eval", "() => document.documentElement.outerHTML", "--filename", str(html)]) \
                and html.is_file():
            got.append(Captured(html, "page_html", f"{what} (page HTML)"))
        else:
            missing.append("page HTML")

    if failing:
        snap = d / f"step-{nn}-snapshot.yml"
        if _run(exe, session, ["snapshot", f"--filename={snap}"]) and snap.is_file():
            got.append(Captured(snap, "a11y", f"{what} (page snapshot)"))
        else:
            missing.append("page snapshot")
        console = d / f"step-{nn}-console.txt"
        if _run(exe, session, ["console", "error"], stdout_file=console) and console.is_file():
            got.append(Captured(console, "console", f"{what} (console errors)"))
        else:
            missing.append("console errors")
    return got, missing
