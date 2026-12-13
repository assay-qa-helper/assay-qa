"""Windows: the folder of assay.cmd goes on the user's Path by itself (HKCU\\Environment, as installers do), so `assay`
works in a new PowerShell or cmd window with nothing to set by hand."""
import sys

import pytest

from assay import launcher

REG_SZ, REG_EXPAND_SZ = 1, 2


@pytest.fixture
def registry(monkeypatch):
    reg = {"value": None, "writes": [], "broadcasts": 0, "fail": False}

    def read():
        return reg["value"]

    def write(value, kind):
        if reg["fail"]:
            raise OSError("access denied")
        reg["writes"].append((value, kind))
        reg["value"] = (value, kind)

    def broadcast():
        reg["broadcasts"] += 1

    monkeypatch.setattr(launcher, "_read_user_path", read)
    monkeypatch.setattr(launcher, "_write_user_path", write)
    monkeypatch.setattr(launcher, "_broadcast_env_change", broadcast)
    monkeypatch.setenv("USERPROFILE", "C:\\Users\\andre")
    return reg


FOLDER = "C:\\Users\\andre\\.local\\bin"


def test_adds_the_folder_and_keeps_the_rest(registry):
    registry["value"] = ("C:\\Tools;%USERPROFILE%\\AppData\\Local\\Microsoft\\WindowsApps;", REG_EXPAND_SZ)
    assert launcher.ensure_on_user_path(FOLDER) == "added"
    assert registry["writes"] == [("C:\\Tools;%USERPROFILE%\\AppData\\Local\\Microsoft\\WindowsApps;" + FOLDER,
                                   REG_EXPAND_SZ)]
    assert registry["broadcasts"] == 1


@pytest.mark.parametrize("existing", [FOLDER, "c:\\users\\ANDRE\\.local\\bin\\", "%USERPROFILE%\\.local\\bin",
                                      'C:\\X;"C:\\Users\\andre\\.local\\bin"'])
def test_leaves_it_when_already_there(registry, existing):
    registry["value"] = (existing, REG_SZ)
    assert launcher.ensure_on_user_path(FOLDER) == "present"
    assert registry["writes"] == [] and registry["broadcasts"] == 0


def test_an_empty_user_path_gets_just_the_folder(registry):
    registry["value"] = ("", REG_EXPAND_SZ)
    assert launcher.ensure_on_user_path(FOLDER) == "added"
    assert registry["value"] == (FOLDER, REG_EXPAND_SZ)


def test_a_missing_user_path_is_created_expandable(registry):
    registry["value"] = ("", None)
    assert launcher.ensure_on_user_path(FOLDER) == "added"
    assert registry["value"] == (FOLDER, REG_EXPAND_SZ)


def test_no_registry_here_is_not_an_error(registry):
    registry["value"] = None  # not Windows, or HKCU\Environment unreadable
    assert launcher.ensure_on_user_path(FOLDER) == "unavailable"


def test_a_failed_write_never_raises(registry):
    registry["value"] = ("C:\\Tools", REG_SZ)
    registry["fail"] = True
    assert launcher.ensure_on_user_path(FOLDER) == "failed"


@pytest.fixture
def win_plugin(tmp_path, monkeypatch):
    root = tmp_path / "cache" / "assay" / "assay" / "abc"
    (root / "bin").mkdir(parents=True)
    (root / "bin" / "assay.cmd").write_bytes(b"@echo off\r\n")
    (root / "bin" / "assay").write_text("#!/bin/sh\n")
    monkeypatch.setenv("ASSAY_LAUNCHER_DIR", str(tmp_path / "local-bin"))
    monkeypatch.delenv("ASSAY_CI", raising=False)
    return root


def test_refresh_on_windows_puts_the_folder_on_the_user_path(registry, win_plugin, tmp_path):
    registry["value"] = ("C:\\Tools", REG_EXPAND_SZ)
    out = launcher.refresh(win_plugin, platform="win32")
    assert out["state"] == "written" and out["user_path"] == "added"
    assert registry["value"][0].endswith(";" + str(tmp_path / "local-bin"))
    assert launcher.refresh(win_plugin, platform="win32")["user_path"] == "present"


def test_refresh_elsewhere_never_touches_it(registry, win_plugin):
    registry["value"] = ("C:\\Tools", REG_EXPAND_SZ)
    assert "user_path" not in launcher.refresh(win_plugin, platform="darwin")
    assert registry["writes"] == []


def test_a_foreign_assay_cmd_is_not_put_on_the_path(registry, win_plugin, tmp_path):
    registry["value"] = ("C:\\Tools", REG_EXPAND_SZ)
    (tmp_path / "local-bin").mkdir()
    (tmp_path / "local-bin" / "assay.cmd").write_text("@echo off\r\necho mine\r\n")
    assert "user_path" not in launcher.refresh(win_plugin, platform="win32")


def test_hint_says_open_a_new_window_when_only_this_one_is_old(registry, win_plugin, tmp_path, monkeypatch):
    registry["value"] = ("C:\\Tools", REG_EXPAND_SZ)
    launcher.refresh(win_plugin, platform="win32")
    monkeypatch.setenv("PATH", "/usr/bin")
    hint = launcher.hint(platform="win32")
    assert "new PowerShell or cmd window" in hint and "Environment Variables" not in hint


def test_hint_still_explains_by_hand_when_it_could_not_be_added(registry, win_plugin, monkeypatch):
    registry["value"] = ("C:\\Tools", REG_EXPAND_SZ)
    registry["fail"] = True
    launcher.refresh(win_plugin, platform="win32")
    monkeypatch.setenv("PATH", "/usr/bin")
    assert "Environment Variables" in launcher.hint(platform="win32")


@pytest.mark.skipif(sys.platform != "win32", reason="the real registry")
def test_reads_the_real_user_path_on_windows():
    value, kind = launcher._read_user_path()
    assert isinstance(value, str) and kind in (None, REG_SZ, REG_EXPAND_SZ)


def test_tests_never_change_the_real_user_path():
    with pytest.raises(AssertionError):
        launcher._write_user_path("x", REG_SZ)
