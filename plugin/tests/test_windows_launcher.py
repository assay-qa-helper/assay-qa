"""bin/assay.cmd: `assay` for the user's own PowerShell or cmd on Windows (Claude Code itself uses bin/assay in Git
Bash). cmd.exe cannot run here, so the file's commands are checked."""
from pathlib import Path

CMD = Path(__file__).resolve().parents[1] / "bin" / "assay.cmd"


def test_cmd_launcher_exists_with_windows_line_endings():
    data = CMD.read_bytes()
    assert data.startswith(b"@echo off") and b"\r\n" in data and b"\n" not in data.replace(b"\r\n", b"")


def test_cmd_launcher_runs_the_venv_python_with_the_plugin_on_its_path():
    text = CMD.read_text(encoding="utf-8")
    assert '%USERPROFILE%\\.assay' in text and "ASSAY_HOME" in text
    assert "\\venv\\Scripts\\python.exe" in text
    assert 'set "PYTHONUTF8=1"' in text
    assert 'set "PYTHONPATH=%PLUGIN_ROOT%;%PYTHONPATH%"' in text
    assert '-m assay %*' in text and "exit /b" in text


def test_cmd_launcher_explains_a_missing_install():
    text = CMD.read_text(encoding="utf-8")
    assert "/assay:setup" in text and '"ok": false' in text
