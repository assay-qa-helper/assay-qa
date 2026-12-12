"""Locations under ASSAY_HOME (default ~/.assay)."""
from __future__ import annotations

import os
from pathlib import Path


def home() -> Path:
    env = os.environ.get("ASSAY_HOME")
    return Path(env).expanduser() if env else Path.home() / ".assay"


def config_file() -> Path:
    return home() / "config.yml"


def secrets_file() -> Path:
    return home() / "secrets.yml"


IS_WINDOWS = os.name == "nt"


def venv_python() -> Path:
    """The venv's interpreter: Scripts/python.exe on Windows, bin/python elsewhere."""
    return venv_dir() / ("Scripts/python.exe" if IS_WINDOWS else "bin/python")


def venv_dir() -> Path:
    return home() / "venv"


def pg_dir() -> Path:
    return home() / "data" / "pg"


def evidence_dir() -> Path:
    return home() / "data" / "evidence"


def tmp_dir() -> Path:
    return home() / "tmp"
def marker_file() -> Path:
    return home() / "state" / "active-agent.json"


def browser_state_dir() -> Path:
    """Saved browser sessions (Playwright storage state) per project, environment and role. Secrets."""
    return home() / "state" / "browser"


def ui_state_file() -> Path:
    """The running local UI's port, pid and instance id (mode 0600). Nothing secret: the login key is never stored."""
    return home() / "state" / "ui.json"


def agent_bindings_dir() -> Path:
    """One small file per bound subagent: its Claude id -> its agent run (mode 0600). Nothing secret."""
    return home() / "state" / "agents"


def exports_dir() -> Path:
    return home() / "exports"
