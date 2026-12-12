"""Self-hosted runners outlive the job: the action must leave nothing running or installed globally on them."""
from pathlib import Path

import yaml

from assay import ci, paths

ACTION = Path(__file__).parents[2] / ".github" / "actions" / "pr-check" / "action.yml"


def _steps():
    return yaml.safe_load(ACTION.read_text())["runs"]["steps"]


def _step(name):
    return next(s for s in _steps() if s.get("name") == name)


def test_claude_code_is_installed_into_the_job_folder_not_globally():
    run = _step("Install Claude Code")["run"]
    assert "npm i -g" not in run and "--global" not in run
    assert '--prefix "$RUNNER_TEMP/claude-code"' in run
    assert '"$RUNNER_TEMP/claude-code/node_modules/.bin" >> "$GITHUB_PATH"' in run


def test_cleanup_step_always_runs_last_and_never_fails_the_job():
    steps = _steps()
    last = steps[-1]
    assert last["name"] == "Stop Assay's local database"
    assert last["if"].startswith("always() && ") and "steps.resolve.outputs.mode == 'review'" in last["if"]
    assert last["continue-on-error"] is True
    assert "assay ci cleanup" in last["run"]
    assert last["env"]["ASSAY_HOME"] == "${{ runner.temp }}/assay-home"


def test_cleanup_with_nothing_running(qa_home):
    assert ci.stop_local_database() == {"stopped": False, "reason": "no local database is running"}


def test_cleanup_stops_the_throwaway_database(qa_home):
    from pgserver.utils import PostmasterInfo

    from assay.storage.db import Database

    Database.open({})  # starts (and migrates) the local pgserver under this test's ASSAY_HOME
    info = PostmasterInfo.read_from_pgdata(paths.pg_dir())
    assert info is not None and info.is_running()
    result = ci.stop_local_database()
    assert result["stopped"] is True and result["pid"] == info.pid
    assert ci.stop_local_database()["stopped"] is False  # second call: nothing left to stop


def test_cleanup_cli_envelope(qa_home, capsys):
    import json

    from assay import cli

    assert cli.main(["ci", "cleanup"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is True and out["stopped"] is False


def _fake_pg_ctl(monkeypatch, effect=None):
    """pgserver's pg_ctl replaced: records its arguments, then raises effect (or succeeds)."""
    from pgserver import _commands

    calls = []

    def pg_ctl(args, pgdata=None, **kwargs):
        calls.append({"args": args, "pgdata": pgdata, **kwargs})
        if effect is not None:
            raise effect
        return ""

    monkeypatch.setattr(_commands, "pg_ctl", pg_ctl)
    return calls


def test_windows_stop_passes_the_wait_to_pg_ctl(qa_home, monkeypatch):
    calls = _fake_pg_ctl(monkeypatch)
    assert ci._stop_local_database_windows(4321, 30.0) == {"stopped": True, "pid": 4321}
    assert calls == [{"args": ["-w", "-t", "30", "-m", "fast", "stop"], "pgdata": paths.pg_dir(), "timeout": 40}]
    calls = _fake_pg_ctl(monkeypatch)
    ci._stop_local_database_windows(4321, 0.2)
    assert calls[0]["args"][1:3] == ["-t", "1"]


def test_windows_stop_reports_pg_ctl_failures(qa_home, monkeypatch):
    import subprocess

    _fake_pg_ctl(monkeypatch, FileNotFoundError(2, "No such file or directory"))
    assert ci._stop_local_database_windows(4321, 30.0) == {
        "stopped": False, "pid": 4321, "reason": "pg_ctl could not be started: No such file or directory"}
    _fake_pg_ctl(monkeypatch, subprocess.CalledProcessError(1, ["pg_ctl"]))
    assert ci._stop_local_database_windows(4321, 30.0) == {
        "stopped": False, "pid": 4321, "reason": "pg_ctl could not stop the local database"}
    _fake_pg_ctl(monkeypatch, subprocess.TimeoutExpired(["pg_ctl"], 40))
    assert ci._stop_local_database_windows(4321, 30.0) == {
        "stopped": False, "pid": 4321, "reason": "still running after 30s"}
