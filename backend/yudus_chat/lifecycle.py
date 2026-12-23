"""The life of one reply: which phase it is in, and a log of what happened when.

    preparing → generating ⇄ executing ⇄ waiting → finalizing → completed | failed
    any of them → stopping → stopped

Once a reply is in one of the last three phases (or `completed`), it is saved and nothing it
started can still change a file. While it is `stopping`, something may be finishing a change. A
reply the app was closed on is found by its saved status, `streaming` (routes/chats.py).

The log has names, states and times, never what was said, read or written.
"""

from __future__ import annotations

import logging
import time
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

log = logging.getLogger(__name__)


class Phase(StrEnum):
    PREPARING = "preparing"
    GENERATING = "generating"
    WAITING = "waiting"  # for the user: an approval, or an answer
    EXECUTING = "executing"
    FINALIZING = "finalizing"
    STOPPING = "stopping"
    COMPLETED = "completed"
    FAILED = "failed"
    STOPPED = "stopped"


P = Phase
ENDED = {P.COMPLETED, P.FAILED, P.STOPPED}
NEXT: dict[Phase, set[Phase]] = {
    P.PREPARING: {P.GENERATING, P.FINALIZING, P.STOPPING},
    P.GENERATING: {P.EXECUTING, P.FINALIZING, P.STOPPING},
    P.EXECUTING: {P.WAITING, P.GENERATING, P.FINALIZING, P.STOPPING},
    P.WAITING: {P.EXECUTING, P.FINALIZING, P.STOPPING},
    P.FINALIZING: {P.COMPLETED, P.FAILED},
    P.STOPPING: {P.STOPPED, P.FAILED},  # failed: what it did couldn't be saved
    P.COMPLETED: set(),
    P.FAILED: set(),
    P.STOPPED: set(),
}


class Run:
    """One reply's phase, and the events not saved yet."""

    def __init__(self) -> None:
        self.phase = Phase.PREPARING
        self.events: list[tuple[str, str, dict[str, Any]]] = []  # (time, event, data)
        self._since = time.perf_counter()

    @property
    def stopping(self) -> bool:
        return self.phase is Phase.STOPPING

    @property
    def ended(self) -> bool:
        return self.phase in ENDED

    def move(self, to: Phase) -> None:
        """Go to a phase. Work that is winding down doesn't take a reply out of `stopping`."""
        if to is self.phase or (self.stopping and to not in NEXT[P.STOPPING]):
            return
        if to not in NEXT[self.phase]:
            log.error("A reply can't go from %s to %s", self.phase, to)
            return
        now = time.perf_counter()
        self.record("phase", was=self.phase, phase=to, ms=round((now - self._since) * 1000))
        self.phase, self._since = to, now

    def record(self, event: str, **data: Any) -> None:
        at = datetime.now(UTC).isoformat(timespec="milliseconds")
        self.events.append((at, event, {k: v for k, v in data.items() if v is not None}))

    def take(self) -> list[tuple[str, str, dict[str, Any]]]:
        """The events since the last time, to save them."""
        events, self.events = self.events, []
        return events
