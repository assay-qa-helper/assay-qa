"""bin/assay and bin/assay-setup under Git Bash on Windows (faked with ASSAY_UNAME) and unchanged on POSIX."""
import os
import subprocess
from pathlib import Path

import pytest

from assay import paths, plugin_config

PLUGIN = Path(__file__).resolve().parents[1]
FAKE_PY = """#!/bin/sh
printf 'ARGS %s\n' "$*" >> "$LAUNCH_LOG"
printf 'PYTHONPATH=%s\n' "$PYTHONPATH" >> "$LAUNCH_LOG"
case "$1" in
  -c) echo "$0" ;;
  -m) if [ "$2" = venv ]; then mkdir -p "$3/Scripts" "$3/bin"; cp "$0" "$3/Scripts/python.exe"; cp "$0" "$3/bin/python"; fi ;;
esac
exit 0
"""


def _exe(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)
    return path


@pytest.fixture
def sandbox(tmp_path):
    home, fakebin, log = tmp_path / "home", tmp_path / "fakebin", tmp_path / "log"
    _exe(fakebin / "cygpath", "#!/bin/sh\nprintf '%s\\n' \"C:/fake$2\" | tr / '\\\\'\n")
    env = {"PATH": f"{fakebin}:/usr/bin:/bin", "HOME": str(tmp_path), "ASSAY_HOME": str(home),
           "LAUNCH_LOG": str(log)}
    return {"home": home, "fakebin": fakebin, "log": log, "env": env, "tmp": tmp_path}


def test_launcher_git_bash_layout(sandbox):
    _exe(sandbox["home"] / "venv" / "Scripts" / "python.exe", FAKE_PY)
    env = dict(sandbox["env"], ASSAY_UNAME="MINGW64_NT-10.0-26100", PYTHONPATH="C:\\other")
    subprocess.run(["sh", str(PLUGIN / "bin" / "assay"), "setup", "check"], env=env, check=True)
    log = sandbox["log"].read_text()
    assert "ARGS -m assay setup check" in log
    pythonpath = next(line for line in log.splitlines() if line.startswith("PYTHONPATH="))[len("PYTHONPATH="):]
    first, rest = pythonpath.split(";", 1)
    assert first.startswith("C:\\fake") and "/" not in first and rest == "C:\\other"


def test_launcher_posix_unchanged(sandbox):
    _exe(sandbox["home"] / "venv" / "bin" / "python", FAKE_PY)
    env = dict(sandbox["env"], ASSAY_UNAME="Darwin", PYTHONPATH="/other")
    subprocess.run(["sh", str(PLUGIN / "bin" / "assay"), "setup", "check"], env=env, check=True)
    log = sandbox["log"].read_text()
    assert f"PYTHONPATH={PLUGIN}:/other" in log


def test_setup_windows_prefers_x64_python(sandbox):
    uvlog = sandbox["tmp"] / "uv.log"
    fake_py = _exe(sandbox["tmp"] / "py312" / "python.exe", FAKE_PY)
    _exe(sandbox["fakebin"] / "uv", f"""#!/bin/sh
echo "$*" >> "{uvlog}"
case "$*" in
  *"python find"*cpython-3.12-windows-x86_64-none*) echo "{fake_py}" ;;
  *"python find"*) exit 1 ;;
esac
exit 0
""")
    env = dict(sandbox["env"], ASSAY_UNAME="MINGW64_NT-10.0-26100", CLAUDE_PLUGIN_ROOT=str(PLUGIN))
    subprocess.run(["sh", str(PLUGIN / "bin" / "assay-setup")], env=env, capture_output=True, timeout=60)
    calls = uvlog.read_text()
    assert "cpython-3.12-windows-x86_64-none" in calls
    log = sandbox["log"].read_text()
    assert f"ARGS -m venv {sandbox['home']}/venv" in log
    assert "ARGS -m pip install -q" in log  # through venv/Scripts/python.exe
    assert (sandbox["home"] / "venv" / "Scripts" / "python.exe").exists()


def test_venv_python_per_platform(monkeypatch, tmp_path):
    monkeypatch.setenv("ASSAY_HOME", str(tmp_path))
    monkeypatch.setattr(paths, "IS_WINDOWS", True)
    assert paths.venv_python() == tmp_path / "venv" / "Scripts" / "python.exe"
    monkeypatch.setattr(paths, "IS_WINDOWS", False)
    assert paths.venv_python() == tmp_path / "venv" / "bin" / "python"


def test_spawn_setup_uses_bash_when_present(monkeypatch, tmp_path):
    seen = []
    monkeypatch.setattr(plugin_config.shutil, "which", lambda name: f"C:/Git/bin/{name}.exe" if name == "bash" else None)
    monkeypatch.setattr(plugin_config.subprocess, "Popen", lambda argv, **k: seen.append(argv))
    plugin_config._spawn_setup(tmp_path / "setup.log")
    assert seen[0][0] == "C:/Git/bin/bash.exe" and seen[0][1].endswith("assay-setup")
