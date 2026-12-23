"""Work in threads that Stop can't leave running.

Cancelling a coroutine that waits for a thread doesn't stop the thread: it would go on changing
files after its reply is reported as stopped and its locks are released. `settled` waits for the
thread to end, whatever happens.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Awaitable, Callable, Iterable
from typing import Any


class HaltedError(Exception):
    """The work ended early, because it was asked to, before it changed anything."""


class Halt:
    """Tells the thread that its work isn't wanted any more."""

    def __init__(self) -> None:
        self._event = threading.Event()

    def set(self) -> None:
        self._event.set()

    def is_set(self) -> bool:
        return self._event.is_set()

    def check(self) -> None:
        """Called by the work where it can still end without having done anything."""
        if self._event.is_set():
            raise HaltedError


async def settled[T](work: Callable[[Halt], T], on_halt: Callable[[], None] | None = None) -> T:
    """Run `work` in a thread and wait until it has ended, also when cancelled.

    When cancelled, `work` is told through its `Halt`, and `on_halt` is called (in a thread) to
    hurry it. If it ends with HaltedError this raises CancelledError. If it completes all the
    same, its result is returned: what it did is done, and must be on record.
    """
    halt = Halt()
    main = asyncio.ensure_future(asyncio.to_thread(work, halt))
    waiting: set[asyncio.Future[Any]] = {main}
    while not main.done():
        try:
            await asyncio.wait(waiting, return_when=asyncio.FIRST_COMPLETED)
        except asyncio.CancelledError:
            if on_halt is not None and not halt.is_set():
                halt.set()
                waiting.add(asyncio.ensure_future(asyncio.to_thread(on_halt)))
            halt.set()
        waiting = {f for f in waiting if f is main or not f.done()}
    try:
        return main.result()
    except HaltedError:
        raise asyncio.CancelledError from None


async def finished(tasks: Iterable[asyncio.Future[Any]]) -> None:
    """Wait until all `tasks` have ended, whatever cancels this meanwhile."""
    left = {t for t in tasks if not t.done()}
    while left:
        try:
            _, left = await asyncio.wait(left)
        except asyncio.CancelledError:
            left = {t for t in left if not t.done()}


async def unbroken[T](work: Awaitable[T]) -> T:
    """Await `work` to its end. Being cancelled meanwhile doesn't end it."""
    task = asyncio.ensure_future(work)
    await finished([task])
    return task.result()


async def to_end[**P, T](work: Callable[P, T], *args: P.args, **kwargs: P.kwargs) -> T:
    """`asyncio.to_thread` for short work that writes: when cancelled, this ends only after the
    thread has."""
    task = asyncio.ensure_future(asyncio.to_thread(work, *args, **kwargs))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        await finished([task])
        raise
