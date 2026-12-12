"""The CLI writes UTF-8 even where Python's stdio default is not (Windows pipes without UTF-8 mode)."""
import json
import os
import subprocess
import sys
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[1]


def _run(tmp_path, **env_overrides):
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONIOENCODING", "PYTHONUTF8")}
    env.update({"ASSAY_HOME": str(tmp_path), "PYTHONPATH": str(PLUGIN), **env_overrides})
    return subprocess.run([sys.executable, "-m", "assay", "config", "set", "user.name", "✅ 検査"],
                          capture_output=True, env=env, timeout=120)


def test_cli_output_is_utf8_without_utf8_mode(tmp_path):
    normal = _run(tmp_path)
    assert normal.returncode == 0, normal.stderr
    # Windows: no UTF-8 mode and no PYTHONIOENCODING is the cp1252 pipe case itself. POSIX: force it.
    forced = {"PYTHONUTF8": "0"} if os.name == "nt" else {"PYTHONUTF8": "0", "PYTHONIOENCODING": "cp1252"}
    narrow = _run(tmp_path, **forced)
    assert narrow.returncode == 0, narrow.stderr
    out = json.loads(narrow.stdout.decode("utf-8"))
    assert out["ok"] is True and out["config"]["user"]["name"] == "✅ 検査"
    assert narrow.stdout == normal.stdout  # the same bytes as a UTF-8 run: nothing changes where UTF-8 already was
