"""The portable exclusive file lock (fcntl on POSIX, msvcrt on Windows)."""
import sys
import threading
import time
import types
from pathlib import Path

from assay import filelock


def test_lock_posix_serialises(tmp_path):
    path, order = tmp_path / "x.lock", []

    def worker(name, hold):
        with filelock.locked(path):
            order.append(f"{name} in")
            time.sleep(hold)
            order.append(f"{name} out")

    first = threading.Thread(target=worker, args=("a", 0.3))
    first.start()
    time.sleep(0.1)
    second = threading.Thread(target=worker, args=("b", 0))
    second.start()
    first.join()
    second.join()
    assert order == ["a in", "a out", "b in", "b out"]


def test_lock_creates_parent(tmp_path):
    with filelock.locked(tmp_path / "deep" / "x.lock"):
        pass
    assert (tmp_path / "deep" / "x.lock").exists()


def test_lock_windows_uses_msvcrt(tmp_path, monkeypatch):
    calls = []
    fake = types.SimpleNamespace(LK_LOCK=1, LK_UNLCK=0,
                                 locking=lambda fd, mode, n: calls.append((mode, n)))
    monkeypatch.setitem(sys.modules, "msvcrt", fake)
    monkeypatch.setattr(filelock, "IS_WINDOWS", True)
    with filelock.locked(tmp_path / "x.lock"):
        calls.append("inside")
    assert calls == [(1, 1), "inside", (0, 1)]


def test_lock_windows_retries_while_busy(tmp_path, monkeypatch):
    attempts = []

    def locking(fd, mode, n):
        attempts.append(mode)
        if mode == 1 and attempts.count(1) < 3:
            raise OSError("busy")

    monkeypatch.setitem(sys.modules, "msvcrt", types.SimpleNamespace(LK_LOCK=1, LK_UNLCK=0, locking=locking))
    monkeypatch.setattr(filelock, "IS_WINDOWS", True)
    with filelock.locked(tmp_path / "x.lock"):
        pass
    assert attempts == [1, 1, 1, 0]


def test_db_first_start_uses_filelock():
    src = (Path(filelock.__file__).parent / "storage" / "db.py").read_text(encoding="utf-8")
    assert "fcntl" not in src and "filelock.locked(" in src


def test_browser_sessions_uses_filelock():
    src = (Path(filelock.__file__).parent / "browser_sessions.py").read_text(encoding="utf-8")
    assert "fcntl" not in src and "filelock.locked(" in src
