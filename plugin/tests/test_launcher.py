"""The `assay` command in the user's terminal (macOS/Linux): ~/.local/bin/assay, kept by the session-start hook."""
import os
import stat
from pathlib import Path

import pytest

from assay import launcher


@pytest.fixture
def plugin(tmp_path):
    root = tmp_path / "cache" / "assay" / "assay" / "abc123"
    (root / "bin").mkdir(parents=True)
    (root / "bin" / "assay").write_text("#!/bin/sh\n")
    return root


@pytest.fixture
def bin_dir(tmp_path, monkeypatch):
    d = tmp_path / "local-bin"
    monkeypatch.setenv("ASSAY_LAUNCHER_DIR", str(d))
    monkeypatch.delenv("ASSAY_CI", raising=False)
    return d


def test_writes_the_launcher_when_missing(plugin, bin_dir):
    assert launcher.refresh(plugin, platform="darwin")["state"] == "written"
    path = bin_dir / "assay"
    text = path.read_text()
    assert text.startswith("#!/bin/sh\n")
    assert launcher.MARK in text
    assert str(plugin / "bin" / "assay") in text
    assert path.stat().st_mode & stat.S_IXUSR


def test_rewrites_it_when_the_plugin_moves(plugin, bin_dir, tmp_path):
    launcher.refresh(plugin, platform="linux")
    newer = tmp_path / "cache" / "assay" / "assay" / "def456"
    (newer / "bin").mkdir(parents=True)
    (newer / "bin" / "assay").write_text("#!/bin/sh\n")
    assert launcher.refresh(newer, platform="linux")["state"] == "written"
    text = (bin_dir / "assay").read_text()
    assert str(newer / "bin" / "assay") in text and "abc123" not in text


def test_leaves_it_alone_when_current(plugin, bin_dir):
    launcher.refresh(plugin, platform="darwin")
    before = (bin_dir / "assay").stat().st_mtime_ns
    assert launcher.refresh(plugin, platform="darwin")["state"] == "current"
    assert (bin_dir / "assay").stat().st_mtime_ns == before


def test_never_replaces_a_file_assay_did_not_write(plugin, bin_dir):
    bin_dir.mkdir()
    (bin_dir / "assay").write_text("#!/bin/sh\necho mine\n")
    assert launcher.refresh(plugin, platform="darwin")["state"] == "foreign"
    assert (bin_dir / "assay").read_text() == "#!/bin/sh\necho mine\n"


def test_path_with_spaces_and_quotes_is_quoted(tmp_path, bin_dir):
    root = tmp_path / "it's here" / "plugin"
    (root / "bin").mkdir(parents=True)
    (root / "bin" / "assay").write_text("#!/bin/sh\n")
    launcher.refresh(root, platform="darwin")
    line = (bin_dir / "assay").read_text().splitlines()[-1]
    assert line.startswith("exec ") and line.endswith(' "$@"')
    import shlex

    assert shlex.split(line)[1] == str(root / "bin" / "assay")


@pytest.mark.parametrize("why, kwargs, env", [
    ("windows", {"platform": "win32"}, {}),
    ("ci", {"platform": "linux"}, {"ASSAY_CI": "1"}),
])
def test_skipped_on_windows_and_in_ci(plugin, bin_dir, monkeypatch, why, kwargs, env):
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    out = launcher.refresh(plugin, **kwargs)
    assert out["state"] == "skipped" and why in out["reason"]
    assert not (bin_dir / "assay").exists()


def test_skipped_for_a_dev_checkout(tmp_path, bin_dir):
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    root = repo / "plugin"
    (root / "bin").mkdir(parents=True)
    (root / "bin" / "assay").write_text("#!/bin/sh\n")
    out = launcher.refresh(root, platform="darwin")
    assert out["state"] == "skipped" and "checkout" in out["reason"]
    assert not (bin_dir / "assay").exists()


def test_skipped_without_the_plugin_script(tmp_path, bin_dir):
    out = launcher.refresh(tmp_path / "nowhere", platform="darwin")
    assert out["state"] == "skipped"
    assert not (bin_dir / "assay").exists()


def test_path_hint_when_the_folder_is_not_on_path(plugin, bin_dir, monkeypatch):
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    monkeypatch.setenv("SHELL", "/bin/zsh")
    launcher.refresh(plugin, platform="darwin")
    hint = launcher.hint(platform="darwin")
    assert hint and str(bin_dir) in hint and "~/.zprofile" in hint


def test_bash_hint_names_bashrc(plugin, bin_dir, monkeypatch):
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    monkeypatch.setenv("SHELL", "/bin/bash")
    launcher.refresh(plugin, platform="linux")
    assert "~/.bashrc" in launcher.hint(platform="linux")


def test_no_hint_when_on_path(plugin, bin_dir, monkeypatch):
    monkeypatch.setenv("PATH", f"/usr/bin{os.pathsep}{bin_dir}")
    launcher.refresh(plugin, platform="darwin")
    assert launcher.hint(platform="darwin") is None


def test_no_hint_without_a_launcher(bin_dir, monkeypatch):
    monkeypatch.setenv("PATH", "/usr/bin")
    assert launcher.hint(platform="darwin") is None


def test_hint_for_a_foreign_file(plugin, bin_dir, monkeypatch):
    bin_dir.mkdir()
    (bin_dir / "assay").write_text("#!/bin/sh\necho mine\n")
    monkeypatch.setenv("PATH", f"/usr/bin{os.pathsep}{bin_dir}")
    hint = launcher.hint(platform="darwin")
    assert hint and "not written by Assay" in hint


def test_session_start_writes_the_launcher(plugin, bin_dir, monkeypatch):
    from assay import hooks, plugin_config

    monkeypatch.setattr(plugin_config, "_spawn_setup", lambda log: None)
    monkeypatch.setattr(launcher, "plugin_root", lambda env=None: plugin)
    monkeypatch.setattr(launcher.sys, "platform", "darwin")
    hooks.session_start({})
    assert (bin_dir / "assay").exists()


def test_session_start_survives_a_launcher_error(bin_dir, monkeypatch):
    from assay import hooks, plugin_config

    monkeypatch.setattr(plugin_config, "_spawn_setup", lambda log: None)

    def boom(*a, **k):
        raise OSError("read-only")

    monkeypatch.setattr(launcher, "refresh", boom)
    assert isinstance(hooks.session_start({}), str)


def test_setup_check_gives_the_path_hint(run_cli, plugin, bin_dir, monkeypatch):
    monkeypatch.setenv("PATH", os.environ.get("PATH", "").replace(str(bin_dir), ""))
    monkeypatch.setattr(launcher.sys, "platform", "darwin")
    launcher.refresh(plugin, platform="darwin")
    out = run_cli("setup", "check")
    assert any(str(bin_dir) in h for h in out["hints"])


def test_tests_never_touch_the_real_home_folder():
    assert Path(os.environ["ASSAY_LAUNCHER_DIR"]) != Path.home() / ".local" / "bin"


def test_setup_tells_users_to_use_their_terminal():
    root = Path(__file__).resolve().parents[2]
    setup = (root / "plugin/skills/setup/SKILL.md").read_text()
    assert '! "${CLAUDE_PLUGIN_ROOT}/bin/assay" secret set' not in setup
    assert "in their own terminal" in setup and "assay secret set <alias>" in setup
    readme = (root / "README.md").read_text()
    assert "~/.local/bin/assay" in readme
