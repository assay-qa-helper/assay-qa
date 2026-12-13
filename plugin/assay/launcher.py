"""The `assay` command in the user's own terminal (macOS, Linux and Windows).

The session-start hook keeps `~/.local/bin/assay` (or `$ASSAY_LAUNCHER_DIR/assay`), a two-line script that runs this
plugin's `bin/assay`. The plugin lives in a versioned folder that changes on every update, so the script is rewritten
whenever its target differs. A file at that path that Assay did not write is never replaced. On Windows the file is
`assay.cmd`, running the plugin's `bin\\assay.cmd`, for PowerShell and cmd. Skipped in CI and when the plugin runs
from a source checkout. Nothing here edits
the user's shell files: `hint()` says which line to add when the folder is not on PATH.
"""
from __future__ import annotations

import os
import shlex
import sys
from pathlib import Path

MARK = "# Written by Assay;"
HEADER = "#!/bin/sh\n" + MARK + " rewritten at each Claude Code start so it follows plugin updates.\n"
WIN_MARK = "rem Written by Assay;"


def bin_dir() -> Path:
    return Path(os.environ.get("ASSAY_LAUNCHER_DIR") or Path.home() / ".local" / "bin")


def plugin_root(env=None) -> Path:
    env = os.environ if env is None else env
    root = env.get("CLAUDE_PLUGIN_ROOT")
    return Path(root) if root else Path(__file__).resolve().parents[1]


def script(target: Path) -> str:
    return HEADER + f'exec {shlex.quote(str(target))} "$@"\n'


def win_script(target: Path) -> str:
    return ("@echo off\r\n" + WIN_MARK + " rewritten at each Claude Code start so it follows plugin updates.\r\n"
            + f'"{target}" %*\r\n')


def _windows(platform: str) -> bool:
    return platform.startswith("win")


def _skip(root: Path, platform: str) -> str | None:
    if os.environ.get("ASSAY_CI") == "1":
        return "ci"
    if (root.parent / ".git").exists():
        return "source checkout: use its bin/assay"
    if _windows(platform):
        return None if (root / "bin" / "assay.cmd").is_file() else "windows: no bin\\assay.cmd in the plugin"
    if not (root / "bin" / "assay").is_file():
        return "no bin/assay in the plugin"
    return None


def refresh(root: Path | None = None, platform: str | None = None) -> dict:
    """Write or update the launcher. {state: written | current | foreign | skipped, path, reason?}."""
    root = Path(root) if root is not None else plugin_root()
    platform = platform or sys.platform
    win = _windows(platform)
    path = bin_dir() / ("assay.cmd" if win else "assay")
    why = _skip(root, platform)
    if why:
        return {"state": "skipped", "path": str(path), "reason": why}
    want = win_script(root / "bin" / "assay.cmd") if win else script(root / "bin" / "assay")
    mark = WIN_MARK if win else MARK
    if path.exists() or path.is_symlink():
        try:
            have = path.read_bytes().decode() if win else path.read_text()
        except (OSError, UnicodeDecodeError):
            return {"state": "foreign", "path": str(path)}
        if mark not in have:
            return {"state": "foreign", "path": str(path)}
        if have == want:
            return {"state": "current", "path": str(path)}
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(".assay.tmp")
    tmp.write_bytes(want.encode())  # bytes: the .cmd keeps its \r\n line ends
    tmp.chmod(0o755)
    os.replace(tmp, path)
    return {"state": "written", "path": str(path)}


def _on_path(folder: Path) -> bool:
    parts = [p for p in os.environ.get("PATH", "").split(os.pathsep) if p]
    try:
        return any(Path(p).expanduser().resolve() == folder.resolve() for p in parts)
    except OSError:
        return False


def hint(platform: str | None = None) -> str | None:
    """A `setup check` hint about the launcher, or None when there is nothing to do."""
    platform = platform or sys.platform
    win = _windows(platform)
    folder = bin_dir()
    path = folder / ("assay.cmd" if win else "assay")
    if not path.exists():
        return None
    try:
        ours = (WIN_MARK if win else MARK) in path.read_text()
    except (OSError, UnicodeDecodeError):
        ours = False
    if not ours:
        return (f"assay command: {path} exists and was not written by Assay, so it was left alone; in a terminal, "
                f"run Assay by its full path ({plugin_root() / 'bin' / ('assay.cmd' if win else 'assay')})")
    if _on_path(folder):
        return None
    if win:
        return (f"assay command: {folder} is not on PATH; add it to your user Path (Settings › System › About › "
                "Advanced system settings › Environment Variables) and open a new terminal, so `assay secret set "
                "<alias>` works in PowerShell and cmd")
    shell = Path(os.environ.get("SHELL", "")).name
    rc = {"zsh": "~/.zprofile", "bash": "~/.bashrc"}.get(shell, "your shell's startup file")
    return (f"assay command: {folder} is not on PATH; add  export PATH=\"{folder}:$PATH\"  to {rc} and open a new "
            f"terminal, so `assay secret set <alias>` works there")
