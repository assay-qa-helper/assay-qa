import os
import shutil
import subprocess
from pathlib import Path

import pytest

PLUGIN = Path(__file__).parents[1]


@pytest.mark.skipif(not shutil.which("bash"), reason="needs bash (Git Bash on Windows)")
def test_bin_assay_runs_the_cli(tmp_path):
    out = subprocess.run(["bash", str(PLUGIN / "bin" / "assay"), "tmp", "file", "x"], capture_output=True, text=True,
                         env={**os.environ, "ASSAY_HOME": str(tmp_path)})
    assert out.returncode == 0 and Path(out.stdout.strip()).parent == tmp_path / "tmp"
