import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

PLUGIN = Path(__file__).parents[1]


def _bash():
    """On Windows, `bash` on PATH can be the WSL launcher (System32), which is not Git Bash."""
    if sys.platform == "win32":
        git_bash = Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "Git" / "bin" / "bash.exe"
        if git_bash.exists():
            return str(git_bash)
    return shutil.which("bash")


@pytest.mark.skipif(not _bash(), reason="needs bash (Git Bash on Windows)")
def test_bin_assay_runs_the_cli(tmp_path):
    out = subprocess.run([_bash(), str(PLUGIN / "bin" / "assay"), "tmp", "file", "x"], capture_output=True, text=True,
                         env={**os.environ, "ASSAY_HOME": str(tmp_path),
                              "PATH": os.pathsep.join([os.path.dirname(sys.executable), os.environ.get("PATH", "")])})
    assert out.returncode == 0 and Path(out.stdout.strip()).parent == tmp_path / "tmp"
