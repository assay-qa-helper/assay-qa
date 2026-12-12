"""Native Windows apps for the flaui driver (FlaUI-MCP, or WinPilot.Mcp with the same tools): availability, finding,
launching and closing the app under test, and filling secrets into its focused field.

Agents drive the app through the MCP server's windows_* tools; Assay does what agents must not: launch and close
the app, and type secrets."""
from __future__ import annotations

import os

IS_WINDOWS = os.name == "nt"
SERVER_MARKERS = ("flaui.mcp", "winpilot-mcp")  # in the MCP server's command


def available() -> bool:
    """Windows, and comtypes (native UI Automation, for secret fill) importable."""
    if not IS_WINDOWS:
        return False
    try:
        import comtypes  # noqa: F401
    except ImportError:
        return False
    return True


def servers() -> list[str]:
    """Claude Code MCP servers that run FlaUI-MCP or WinPilot.Mcp."""
    from assay import plugin_config

    return [name for name, where in plugin_config._mcp_servers()
            if any(m in where.lower() for m in SERVER_MARKERS)]


def setup_hint(app: str) -> str | None:
    if not IS_WINDOWS:
        return (f"app {app}: the flaui driver drives Windows apps; run Assay (Claude Code) on that Windows machine")
    if not available():
        return "the flaui driver needs comtypes in Assay's environment: run /assay:setup again"
    if not servers():
        return ("add FlaUI-MCP to Claude Code: claude mcp add flaui -- <path>\\FlaUI.Mcp.exe (WinPilot.Mcp works the "
                "same way)")
    return None
