"""The `assay` command in the user's own terminal (macOS and Linux).

The session-start hook keeps `~/.local/bin/assay` (or `$ASSAY_LAUNCHER_DIR/assay`), a two-line script that runs this
plugin's `bin/assay`. The plugin lives in a versioned folder that changes on every update, so the script is rewritten
whenever its target differs. A file at that path that Assay did not write is never replaced. Skipped on Windows (its
launcher comes with the Windows support), in CI, and when the plugin runs from a source checkout. Nothing here edits
the user's shell files: `hint()` says which line to add when the folder is not on PATH.
"""
from __future__ import annotations

import os
import shlex
import sys
from pathlib import Path

MARK = "# Written by Assay;"
HEADER = "#!/bin/sh\n" + MARK + " rewritten at each Claude Code start so it follows plugin updates.\n"


def bin_dir() -> Path:
    return Path(os.environ.get("ASSAY_LAUNCHER_DIR") or Path.home() / ".local" / "bin")


def plugin_root(env=None) -> Path:
    env = os.environ if env is None else env
    root = env.get("CLAUDE_PLUGIN_ROOT")
    return Path(root) if root else Path(__file__).resolve().parents[1]


def script(target: Path) -> str:
    return HEADER + f'exec {shlex.quote(str(target))} "$@"\n'


def _skip(root: Path, platform: str) -> str | None:
    if platform.startswith("win"):
        return "windows: the launcher comes with the Windows support"
    if os.environ.get("ASSAY_CI") == "1":
        return "ci"
    if (root.parent / ".git").exists():
        return "source checkout: use its bin/assay"
    if not (root / "bin" / "assay").is_file():
        return "no bin/assay in the plugin"
    return None


def refresh(root: Path | None = None, platform: str | None = None) -> dict:
    """Write or update the launcher. {state: written | current | foreign | skipped, path, reason?}."""
    root = Path(root) if root is not None else plugin_root()
    platform = platform or sys.platform
    path = bin_dir() / "assay"
    why = _skip(root, platform)
    if why:
        return {"state": "skipped", "path": str(path), "reason": why}
    want = script(root / "bin" / "assay")
    if path.exists() or path.is_symlink():
        try:
            have = path.read_text()
        except (OSError, UnicodeDecodeError):
            return {"state": "foreign", "path": str(path)}
        if MARK not in have:
            return {"state": "foreign", "path": str(path)}
        if have == want:
            return {"state": "current", "path": str(path)}
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(".assay.tmp")
    tmp.write_text(want)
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
    if platform.startswith("win"):
        return None
    folder = bin_dir()
    path = folder / "assay"
    if not path.exists():
        return None
    try:
        ours = MARK in path.read_text()
    except (OSError, UnicodeDecodeError):
        ours = False
    if not ours:
        return (f"assay command: {path} exists and was not written by Assay, so it was left alone; in a terminal, "
                f"run Assay by its full path ({plugin_root() / 'bin' / 'assay'})")
    if _on_path(folder):
        return None
    shell = Path(os.environ.get("SHELL", "")).name
    rc = {"zsh": "~/.zprofile", "bash": "~/.bashrc"}.get(shell, "your shell's startup file")
    return (f"assay command: {folder} is not on PATH; add  export PATH=\"{folder}:$PATH\"  to {rc} and open a new "
            f"terminal, so `assay secret set <alias>` works there")
