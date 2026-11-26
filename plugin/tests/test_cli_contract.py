import json

from assay import cli, paths
from assay.errors import NotFound


@cli.command("dummy", "run", help="a test command")
def _dummy_run(args):
    return {"x": 1}


@cli.command("dummy", "missing", help="always not found")
def _dummy_missing(args):
    raise NotFound("no such test")


def _out(capsys):
    return json.loads(capsys.readouterr().out)


def test_success_prints_ok_json(capsys):
    assert cli.main(["dummy", "run"]) == 0
    assert _out(capsys) == {"ok": True, "x": 1}


def test_qaerror_prints_error_shape(capsys):
    assert cli.main(["dummy", "missing"]) == 1
    assert _out(capsys) == {"ok": False, "error": {"code": "not_found", "message": "no such test"}}


def test_help_json_lists_commands(capsys):
    assert cli.main(["--help-json"]) == 0
    out = _out(capsys)
    assert out["ok"] is True
    assert out["commands"]["dummy run"] == "a test command"


def test_home_respects_env(tmp_path, monkeypatch):
    monkeypatch.setenv("ASSAY_HOME", str(tmp_path))
    assert paths.pg_dir() == tmp_path / "data" / "pg"
    assert paths.evidence_dir() == tmp_path / "data" / "evidence"
