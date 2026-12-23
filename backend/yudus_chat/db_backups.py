"""Copies of the database in `<data dir>/backups`: one before each schema upgrade, one a day.

Deleting a chat promises that its text is gone, so deletions are applied to the copies too
(`forget`). A copy that can't be cleaned is removed instead.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import sqlite3
from contextlib import closing
from datetime import date, datetime
from pathlib import Path

log = logging.getLogger("yudus_chat.backups")

FOLDER = "backups"
KEEP_DAILY = 3
KEEP_UPGRADE = 2
CHECK_EVERY = 3600.0  # seconds; a copy is made only when the day has none yet


def snapshot(source: Path, target: Path) -> None:
    """Copy a live database to `target`, checked, all or nothing."""
    target.parent.mkdir(parents=True, exist_ok=True)
    part = target.with_name(target.name + ".part")
    part.unlink(missing_ok=True)
    try:
        with closing(sqlite3.connect(source)) as src, closing(sqlite3.connect(part)) as dst:
            src.backup(dst)
            # One self-contained file, without -wal / -shm beside it.
            dst.execute("PRAGMA journal_mode = DELETE")
            result = dst.execute("PRAGMA quick_check").fetchone()[0]
            if result != "ok":
                raise sqlite3.DatabaseError(f"the copy is damaged: {result}")
        os.replace(part, target)
    finally:
        part.unlink(missing_ok=True)


def _prune(folder: Path, pattern: str, keep: int) -> None:
    # Dates are in the names, so they sort by age.
    for old in sorted(folder.glob(pattern), reverse=True)[keep:]:
        old.unlink(missing_ok=True)


def before_upgrade(source: Path, version: int) -> None:
    """Keep the database as it was at schema `version`. A failure is logged, not raised:
    each migration is a transaction, so it can't leave the database half upgraded."""
    folder = source.parent / FOLDER
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    try:
        snapshot(source, folder / f"upgrade-{stamp}-v{version}.sqlite3")
        _prune(folder, "upgrade-*.sqlite3", KEEP_UPGRADE)
    except (OSError, sqlite3.Error) as exc:
        log.warning("Couldn't back up the database before upgrading it: %s", exc)


def daily(source: Path, today: date | None = None) -> bool:
    """Make today's copy unless it exists. True if one was made.

    A database without chats isn't copied: there is nothing to protect, and after a loss it
    would push out the good copies.
    """
    folder = source.parent / FOLDER
    target = folder / f"daily-{(today or date.today()).isoformat()}.sqlite3"
    if target.exists():
        return False
    with closing(sqlite3.connect(source)) as db:
        if db.execute("SELECT 1 FROM chats LIMIT 1").fetchone() is None:
            return False
    snapshot(source, target)
    _prune(folder, "daily-*.sqlite3", KEEP_DAILY)
    return True


def forget(source: Path, ids: list[str] | None) -> None:
    """Delete chats (None = all) from every copy."""
    for path in sorted((source.parent / FOLDER).glob("*.sqlite3")):
        try:
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("PRAGMA secure_delete = ON")
                tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master")}
                for table, col in (
                    ("run_events", "chat_id"),
                    ("withdrawn", "chat_id"),
                    ("messages_fts", "chat_id"),
                    ("attachments", "chat_id"),
                    ("messages", "chat_id"),
                    ("chats", "id"),
                ):
                    if table not in tables:
                        continue  # a copy from before that table existed
                    if ids is None:
                        db.execute(f"DELETE FROM {table}")
                    else:
                        db.executemany(f"DELETE FROM {table} WHERE {col} = ?", [(i,) for i in ids])
        except sqlite3.Error as exc:
            log.warning("Removing the backup %s: couldn't delete chats from it (%s)", path, exc)
            try:
                path.unlink(missing_ok=True)
            except OSError as err:
                log.error("Deleted chats may remain in %s: %s", path, err)


class Backups:
    """Runs the daily copies while the app is open, and deletions on the copies."""

    def __init__(self, source: Path) -> None:
        self.source = source
        # A deletion waits for a copy being made, so that copy is cleaned as well.
        self._lock = asyncio.Lock()
        self._task: asyncio.Task[None] | None = None

    def start(self) -> None:
        self._task = asyncio.create_task(self._loop(), name="db-backups")

    async def _loop(self) -> None:
        while True:
            try:
                async with self._lock:
                    await asyncio.to_thread(daily, self.source)
            except (OSError, sqlite3.Error) as exc:
                log.warning("The daily database backup failed: %s", exc)
            await asyncio.sleep(CHECK_EVERY)

    async def forget(self, ids: list[str] | None) -> None:
        async with self._lock:
            await asyncio.to_thread(forget, self.source, ids)

    async def close(self) -> None:
        if self._task is None:
            return
        async with self._lock:  # let a copy in progress finish
            self._task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await self._task
