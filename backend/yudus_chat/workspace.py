"""Who may change a folder now: one set of claims for the whole app.

Several chats can work in the same folder, and a round's calls run at once. A snippet or a command
can change anything in the folder, so it has the folder to itself. File tools change one file each
(which has a lock of its own, tools/files.py), so they share the folder with each other. A folder
inside another one counts as the same place. Claims are granted in the order they are made.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
from collections.abc import AsyncIterator
from pathlib import Path


class _Claim:
    def __init__(self, root: Path, alone: bool) -> None:
        self.parts = Path(os.path.normcase(os.path.realpath(root))).parts
        self.alone = alone
        self.granted: asyncio.Future[None] | None = None

    def excludes(self, other: _Claim) -> bool:
        n = min(len(self.parts), len(other.parts))
        return (self.alone or other.alone) and self.parts[:n] == other.parts[:n]


_claims: list[_Claim] = []  # held and waiting, oldest first


def _free(claim: _Claim) -> bool:
    """Whether nothing claimed before it is in its way."""
    for c in _claims:
        if c is claim:
            break
        if c.excludes(claim):
            return False
    return True


def busy(root: Path) -> bool:
    """Whether a change of a file in `root` would have to wait."""
    return not _free(_Claim(root, alone=False))


@contextlib.asynccontextmanager
async def claim(root: Path | None, *, alone: bool) -> AsyncIterator[None]:
    """Hold `root` while changing something in it. `alone`: nobody else may. None: no folder."""
    if root is None:
        yield
        return
    mine = _Claim(root, alone)
    _claims.append(mine)
    try:
        if not _free(mine):
            mine.granted = asyncio.get_running_loop().create_future()
            await mine.granted
        yield
    finally:
        _claims.remove(mine)
        for c in _claims:
            if c.granted is not None and not c.granted.done() and _free(c):
                c.granted.set_result(None)
