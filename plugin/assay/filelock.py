"""An exclusive lock on a file, held for a `with` block: fcntl.flock on POSIX, msvcrt.locking on Windows."""
from __future__ import annotations

import contextlib
import os
import time
from pathlib import Path
from typing import Iterator

IS_WINDOWS = os.name == "nt"


@contextlib.contextmanager
def locked(path: Path) -> Iterator[None]:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a+") as fh:
        if IS_WINDOWS:
            import msvcrt

            while True:  # LK_LOCK itself gives up after about 10 s; keep waiting like flock does
                try:
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_LOCK, 1)
                    break
                except OSError:
                    time.sleep(0.05)
            try:
                yield
            finally:
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(fh, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(fh, fcntl.LOCK_UN)
