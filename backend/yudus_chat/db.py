"""SQLite storage: one connection for the app's lifetime, schema migrated by PRAGMA user_version."""

from __future__ import annotations

from pathlib import Path

import aiosqlite

DB_FILENAME = "yudus-chat.sqlite3"

# Each entry migrates from version i to i + 1. Append only; never edit a shipped migration.
MIGRATIONS: list[str] = [
    """
    CREATE TABLE endpoints (
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        base_url TEXT NOT NULL,
        api_key TEXT,
        enabled INTEGER NOT NULL DEFAULT 1,
        kind TEXT NOT NULL DEFAULT 'auto',
        sort INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL
    );
    """,
]


async def connect(data_dir: Path | None) -> aiosqlite.Connection:
    """Open the database in `data_dir` (in memory when None) and bring its schema up to date."""
    path = ":memory:" if data_dir is None else str(data_dir / DB_FILENAME)
    db = await aiosqlite.connect(path)
    db.row_factory = aiosqlite.Row
    await db.execute("PRAGMA foreign_keys = ON")
    await db.execute("PRAGMA secure_delete = ON")
    if data_dir is not None:
        await db.execute("PRAGMA journal_mode = WAL")
    await migrate(db)
    return db


async def migrate(db: aiosqlite.Connection) -> None:
    async with db.execute("PRAGMA user_version") as cur:
        row = await cur.fetchone()
    version = row[0] if row else 0
    for i in range(version, len(MIGRATIONS)):
        await db.executescript(f"BEGIN;\n{MIGRATIONS[i]}\nPRAGMA user_version = {i + 1};\nCOMMIT;")
