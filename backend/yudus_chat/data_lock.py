"""One running app per data folder.

The lock is the operating system's, on `<data dir>/app.lock`, so it goes away with the process
even after a crash. The file also says where the running app is, for a second launch to use.
"""

from __future__ import annotations

import errno
import logging
import os
import time
from pathlib import Path

log = logging.getLogger("yudus_chat.lock")

LOCK_FILE = "app.lock"
# Locked byte: far past the text, because Windows also blocks reading a locked range.
OFFSET = 1 << 30
IN_USE = {errno.EACCES, errno.EAGAIN, errno.EDEADLK}


def _lock(fd: int) -> None:
    if os.name == "nt":
        import msvcrt

        os.lseek(fd, OFFSET, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)


class DataLock:
    def __init__(self, data_dir: Path) -> None:
        self.path = data_dir / LOCK_FILE
        self._fd: int | None = None

    def acquire(self) -> bool:
        """False if another running app has this data folder."""
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            _lock(fd)
        except OSError as exc:
            if exc.errno in IN_USE:
                os.close(fd)
                return False
            # Some network drives can't lock: run without the protection.
            log.warning("Couldn't lock the data folder: %s", exc)
        self._fd = fd
        os.ftruncate(fd, 0)  # the last run's address
        return True

    def set_url(self, url: str) -> None:
        """Say where the app is served (without its access token)."""
        if self._fd is not None:
            os.lseek(self._fd, 0, os.SEEK_SET)
            os.write(self._fd, url.encode())

    def stamp(self) -> int | None:
        """Changes when another app takes the folder over (it writes its address)."""
        try:
            return self.path.stat().st_mtime_ns
        except OSError:
            return None

    def running_url(self, wait: float = 5.0) -> str | None:
        """Where the app holding the lock is served. It may still be starting, so wait a bit."""
        deadline = time.monotonic() + wait
        while True:
            try:
                url = self.path.read_text("utf-8").strip()
            except OSError:
                url = ""
            if url or time.monotonic() >= deadline:
                return url or None
            time.sleep(0.1)

    def release(self) -> None:
        if self._fd is not None:
            os.close(self._fd)  # also drops the lock
            self._fd = None
