"""The `assay` command follows a plugin update at once: after /plugin update (and /reload-plugins), the next `assay`
typed in a terminal runs the newly installed version, with no new Claude Code session needed."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from assay import launcher


def _root(tmp_path, name, says):
    root = tmp_path / "cache" / "assay" / "assay" / name
    (root / "assay").mkdir(parents=True)
    (root / "assay" / "__init__.py").write_text("")
    (root / "assay" / "__main__.py").write_text(f"import os, sys\nprint({says!r}, os.environ.get('ASSAY_VIA_LAUNCHER'),"
                                                " sys.argv[1:])\nsys.exit(3)\n")
    (root / "bin").mkdir()
    (root / "bin" / "assay").write_text("#!/bin/sh\n")
    (root / "bin" / "assay.cmd").write_text("@echo off\r\n")
    return root


@pytest.fixture
def claude(tmp_path, monkeypatch):
    cfg = tmp_path / "claude-config"
    (cfg / "plugins").mkdir(parents=True)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(cfg))
    monkeypatch.setenv("ASSAY_LAUNCHER_DIR", str(tmp_path / "local-bin"))
    monkeypatch.delenv("ASSAY_CI", raising=False)

    def installed(*entries, other=None):
        plugins = {"assay@assay": [{"scope": s, "installPath": str(p), "lastUpdated": t} for s, p, t in entries]}
        if other:
            plugins["playwright@x"] = [{"scope": "user", "installPath": str(other), "lastUpdated": "2099-01-01"}]
        (cfg / "plugins" / "installed_plugins.json").write_text(json.dumps({"version": 2, "plugins": plugins}))
    return installed


def test_installed_root_is_the_latest_updated_assay(tmp_path, claude):
    old, new = _root(tmp_path, "old", "old"), _root(tmp_path, "new", "new")
    claude(("user", old, "2026-12-01T00:00:00Z"), ("local", new, "2026-12-13T10:00:00Z"), other=tmp_path)
    assert launcher.installed_root() == new


def test_installed_root_skips_a_folder_that_is_gone(tmp_path, claude):
    old = _root(tmp_path, "old", "old")
    claude(("user", old, "2026-12-01T00:00:00Z"), ("user", tmp_path / "deleted", "2026-12-13T00:00:00Z"))
    assert launcher.installed_root() == old


@pytest.mark.parametrize("text", [None, "not json", "[]", '{"plugins": {"assay@assay": "x"}}'])
def test_installed_root_is_none_without_a_usable_list(tmp_path, claude, text):
    if text is not None:
        (tmp_path / "claude-config" / "plugins" / "installed_plugins.json").write_text(text)
    assert launcher.installed_root() is None


def test_the_launcher_marks_its_runs(tmp_path):
    assert "ASSAY_VIA_LAUNCHER=1" in launcher.script(tmp_path / "bin" / "assay")
    win = launcher.win_script(tmp_path / "bin" / "assay.cmd")
    assert win.startswith("@echo off\r\nsetlocal\r\n") and 'set "ASSAY_VIA_LAUNCHER=1"' in win


def test_runs_the_newer_version_and_repoints_the_launcher(tmp_path, claude, monkeypatch, capfd):
    old, new = _root(tmp_path, "old", "old"), _root(tmp_path, "new", "new")
    claude(("user", new, "2026-12-13T10:00:00Z"))
    monkeypatch.setattr(launcher.sys, "platform", "linux")
    env = {"ASSAY_VIA_LAUNCHER": "1", "PYTHONPATH": str(old), "PATH": "/usr/bin:/bin",
           "ASSAY_HOME": os.environ["ASSAY_HOME"]}
    assert launcher.follow(["setup", "check"], env=env, mine=old) == 3
    out = capfd.readouterr().out
    assert "new None ['setup', 'check']" in out  # the newer code ran, and it will not follow again
    assert str(new / "bin" / "assay") in (tmp_path / "local-bin" / "assay").read_text()


@pytest.mark.parametrize("env", [{}, {"ASSAY_VIA_LAUNCHER": "1"}])
def test_does_nothing_when_not_launched_or_already_current(tmp_path, claude, env):
    mine = _root(tmp_path, "cur", "cur")
    claude(("user", mine, "2026-12-13T10:00:00Z"))
    assert launcher.follow(["x"], env=dict(env), mine=mine) is None


def test_does_nothing_without_an_installed_list(tmp_path, claude):
    assert launcher.follow(["x"], env={"ASSAY_VIA_LAUNCHER": "1"}, mine=_root(tmp_path, "cur", "cur")) is None


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX shell launcher")
def test_end_to_end_through_the_written_launcher(tmp_path, claude):
    """The launcher written for the old version runs the new one after an update, with nothing else refreshed."""
    old, new = _root(tmp_path, "old", "old"), _root(tmp_path, "new", "new")
    (old / "bin" / "assay").write_text(f'#!/bin/sh\nPYTHONPATH="{old}:{Path(launcher.__file__).resolve().parents[1]}" '
                                       f'exec {sys.executable} -m assay "$@"\n')
    (old / "bin" / "assay").chmod(0o755)
    (old / "assay" / "__main__.py").unlink()
    (old / "assay" / "__init__.py").unlink()
    (old / "assay").rmdir()  # the old version's code is this checkout's, which has follow()
    claude(("user", old, "2026-12-01T00:00:00Z"))
    launcher.refresh(old, platform="linux")
    claude(("user", new, "2026-12-13T10:00:00Z"))  # /plugin update
    out = subprocess.run([str(tmp_path / "local-bin" / "assay"), "version"], capture_output=True, text=True)
    assert out.returncode == 3 and "new None ['version']" in out.stdout
