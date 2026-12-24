"""Writing files whole or not at all.

New content goes to a temporary file next to the target, which then takes the target's place in
one step. A crash, a full disk or a stopped reply leaves the old file or the new one, never half
of one. The one exception is a file that another program has open on Windows (see `_over`): if
that fails and the old content can't be put back either, PartialWriteError says so.
"""

from __future__ import annotations

import contextlib
import errno
import hashlib
import os
import re
import secrets
import shutil
import sys
import time
from collections.abc import Callable, Iterable
from io import FileIO
from pathlib import Path

# On Windows a file can't be replaced while another program has it open. Virus scanners and
# previews do that for moments, so it is tried a few times.
TRIES = 5
PAUSE = 0.1


# What Windows calls a file for the instant in which another takes its place.
_PASSING = re.compile(r"~RF[0-9a-f]+\.TMP$", re.IGNORECASE)


def real_path(path: Path | str) -> Path:
    """`path` with links resolved. On Windows, `os.path.realpath` can give another name, or the
    same one starting with `\\\\?\\`, if the file is replaced just then: that is asked again."""
    for _ in range(20):
        real = os.path.realpath(path)
        odd = real.startswith("\\\\?\\") and not str(path).startswith("\\\\?\\")
        if not (odd and len(real) < 250) and not _PASSING.search(real):
            break
        time.sleep(0.005)
    return Path(real)


UNKNOWN = "?"  # instead of a hash: the content couldn't be read


class PartialWriteError(OSError):
    """Writing failed, and the file isn't as it was: it is half written, or gone. Any other error
    of `write` means that nothing was changed."""

    def __init__(self, path: Path, old: bytes | None, found: str | None) -> None:
        super().__init__(errno.EIO, "Writing failed half way, and the file is damaged", str(path))
        self.old = old  # what it had, if that is known
        # The hash of what the write left in it (None: it is gone), taken before anyone else could
        # change it. What is in it later may be someone else's.
        self.found = found


def _beside(path: Path) -> Path:
    return path.with_name(f".{path.name[:100]}.{secrets.token_hex(4)}.tmp")


def is_temporary(name: str) -> bool:
    """Whether a file is one that `write` has beside the real one for a moment."""
    return re.fullmatch(r"\..+\.[0-9a-f]{8}\.tmp", name) is not None


def _swap(tmp: Path, path: Path) -> None:
    if sys.platform == "win32":
        import ctypes

        # Unlike a rename, this keeps the target's permissions, attributes and other streams (the
        # mark that says a file came from the internet).
        ignore_merge_errors = 2
        if ctypes.windll.kernel32.ReplaceFileW(
            str(path), str(tmp), None, ignore_merge_errors, None, None
        ):
            return
        # It may have failed after it took the old file away (errors 1176 and 1177). The new one
        # has to get there then: there is nothing else any more.
        for _ in range(20):
            if path.exists():
                break
            with contextlib.suppress(PermissionError):
                return os.replace(tmp, path)
            time.sleep(PAUSE)
        if not path.exists():
            try:
                return os.replace(tmp, path)
            except OSError as exc:
                raise PartialWriteError(path, None, None) from exc
    os.replace(tmp, path)


def _open_alone(path: Path) -> FileIO:
    """Open a file on Windows so that nobody else can write to it meanwhile, only read."""
    import ctypes
    import msvcrt
    from ctypes import wintypes

    create = ctypes.WinDLL("kernel32", use_last_error=True).CreateFileW
    create.restype = wintypes.HANDLE
    create.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    read_write, share_read, open_existing, normal = 0xC0000000, 1, 3, 0x80
    handle = create(str(path), read_write, share_read, None, open_existing, normal, None)
    if handle == wintypes.HANDLE(-1).value:
        raise PermissionError(
            errno.EACCES, "The file can't be changed: another program has it open", str(path)
        )
    # Without a buffer: one that couldn't be written would be in the way of putting it back.
    return FileIO(msvcrt.open_osfhandle(handle, os.O_RDWR | os.O_BINARY), "r+")


def _fill(f: FileIO, chunks: Iterable[bytes]) -> None:
    """Make an open file hold this, and nothing else."""
    f.seek(0)
    for chunk in chunks:
        rest = memoryview(chunk)
        while rest:
            rest = rest[f.write(rest) :]
    f.truncate()
    os.fsync(f.fileno())


def _put_back(f: FileIO, old: bytes) -> bool:
    """Whether the file verifiably has its old content again."""
    for n in range(TRIES):
        if n:
            time.sleep(PAUSE)
        with contextlib.suppress(OSError):
            _fill(f, [old])
            f.seek(0)
            if f.readall() == old:
                return True
    return False


def _over(tmp: Path, path: Path, check: Callable[[], None]) -> None:
    """Write over a file that can't be replaced because a program has it open, if that program
    only reads it. Not in one step, so the old content is put back if it fails."""
    with _open_alone(path) as f:
        check()  # from here on nobody else can write to it
        old = f.readall()
        try:
            with tmp.open("rb") as new:
                _fill(f, iter(lambda: new.read(1 << 20), b""))
        except BaseException as exc:
            if not _put_back(f, old):
                found = UNKNOWN
                with contextlib.suppress(OSError):
                    f.seek(0)
                    found = hashlib.sha256(f.readall()).hexdigest()
                raise PartialWriteError(path, old, found) from exc
            raise


def _replace(tmp: Path, path: Path, check: Callable[[], None]) -> None:
    for _ in range(TRIES):
        try:
            check()  # each time: it may have been saved while this waited
            return _swap(tmp, path)
        except PermissionError:
            if sys.platform != "win32":
                raise
            time.sleep(PAUSE)
    _over(tmp, path, check)


def _create(tmp: Path, path: Path) -> None:
    """Give `tmp` the name `path`. Raises FileExistsError if something has it by now."""
    if sys.platform == "win32":
        os.rename(tmp, path)
        return
    try:
        os.link(tmp, path)
    except FileExistsError:
        raise
    except OSError:  # a file system without links
        if path.exists():
            raise FileExistsError(errno.EEXIST, "File exists", str(path)) from None
        os.rename(tmp, path)


class SourceChangedError(OSError):
    """The file to copy isn't the one that was meant."""


def write(
    path: Path,
    source: bytes | Path,
    *,
    new: bool = False,
    check: Callable[[], None] = lambda: None,
    expect: str | None = None,
) -> str:
    """Make `path` hold `source` (its bytes, or a file to copy). Returns the SHA-256 of what was
    written: reading the file again could find what someone else has saved since.

    `new`: the file must not exist; FileExistsError if it does. `check` is called when all is
    written and only the last step is left, before each try at it: if it raises, nothing has
    changed. `expect`: the SHA-256 the content must have; SourceChangedError if what was copied
    is something else.
    """
    if not new and path.exists() and not os.access(path, os.W_OK):
        raise PermissionError(errno.EACCES, "The file is read-only", str(path))
    tmp = _beside(path)
    digest = hashlib.sha256()
    try:
        with tmp.open("xb") as f:
            if isinstance(source, bytes):
                digest.update(source)
                f.write(source)
            else:
                with source.open("rb") as s:
                    while chunk := s.read(1 << 20):
                        digest.update(chunk)
                        f.write(chunk)
                if expect not in (None, digest.hexdigest()):
                    raise SourceChangedError(errno.EAGAIN, "The file changed", str(source))
            f.flush()
            os.fsync(f.fileno())
        if not new:
            with contextlib.suppress(OSError):
                shutil.copymode(path, tmp)
        if new:
            check()
            _create(tmp, path)
        else:
            _replace(tmp, path, check)
        return digest.hexdigest()
    finally:
        with contextlib.suppress(OSError):
            tmp.unlink(missing_ok=True)
