"""SQLite storage: one connection for the app's lifetime, schema migrated by PRAGMA user_version."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from weakref import WeakKeyDictionary

import aiosqlite

from . import db_backups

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
    # M2: saved chats. Messages form a tree (regenerate / edit add siblings); the conversation
    # is the path from the root to chats.active_leaf_id.
    """
    CREATE TABLE chats (
        id TEXT PRIMARY KEY,
        title TEXT NOT NULL DEFAULT '',
        endpoint_id TEXT,
        model_id TEXT,
        system_prompt TEXT,
        params_json TEXT,
        tools_json TEXT,
        active_leaf_id TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    );
    CREATE INDEX chats_updated ON chats (updated_at DESC);
    CREATE TABLE messages (
        id TEXT PRIMARY KEY,
        chat_id TEXT NOT NULL REFERENCES chats (id) ON DELETE CASCADE,
        parent_id TEXT,
        role TEXT NOT NULL,
        content_json TEXT NOT NULL,
        reasoning TEXT,
        tool_calls_json TEXT,
        tool_call_id TEXT,
        tool_name TEXT,
        model_id TEXT,
        stats_json TEXT,
        created_at TEXT NOT NULL
    );
    CREATE INDEX messages_chat ON messages (chat_id, created_at);
    CREATE TABLE settings (
        key TEXT PRIMARY KEY,
        value_json TEXT NOT NULL
    );
    -- Sidebar search. Rows are kept in step with `messages` by chat_store.
    CREATE VIRTUAL TABLE messages_fts USING fts5 (
        text, chat_id UNINDEXED, message_id UNINDEXED, tokenize = 'unicode61 remove_diacritics 2'
    );
    -- Deleted text is removed from the index right away, not left until the next merge.
    INSERT INTO messages_fts (messages_fts, rank) VALUES ('secure-delete', 1);
    """,
    # M4: tools that ask first can be allowed per chat; MCP servers.
    """
    ALTER TABLE chats ADD COLUMN allow_tools_json TEXT;
    CREATE TABLE mcp_servers (
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL UNIQUE,
        transport TEXT NOT NULL,          -- 'stdio' | 'http'
        command TEXT,
        args_json TEXT,
        env_json TEXT,
        url TEXT,
        headers_json TEXT,
        enabled INTEGER NOT NULL DEFAULT 1,
        tool_policy_json TEXT,            -- tool name → 'auto' | 'ask' | 'off'; missing = 'ask'
        sort INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL
    );
    """,
    # M5: per-model overrides; files attached to user messages (images, text files).
    """
    CREATE TABLE model_overrides (
        endpoint_id TEXT NOT NULL REFERENCES endpoints (id) ON DELETE CASCADE,
        model_id TEXT NOT NULL,
        hidden INTEGER,                   -- null = as detected
        context_len INTEGER,
        caps_json TEXT,                   -- {"tools": bool, "vision": bool, "reasoning": bool}
        params_json TEXT,                 -- sampling, extra_body, text_tool_calls
        PRIMARY KEY (endpoint_id, model_id)
    );
    CREATE TABLE attachments (
        id TEXT PRIMARY KEY,
        chat_id TEXT NOT NULL REFERENCES chats (id) ON DELETE CASCADE,
        name TEXT NOT NULL,
        mime TEXT NOT NULL,
        size INTEGER NOT NULL,
        data BLOB NOT NULL,
        created_at TEXT NOT NULL
    );
    CREATE INDEX attachments_chat ON attachments (chat_id);
    """,
    # Chats kept at the top of the sidebar.
    """
    ALTER TABLE chats ADD COLUMN pinned INTEGER NOT NULL DEFAULT 0;
    """,
    # Endpoints with an empty name are named after their server and address. Names the app made
    # up before ("llama.cpp :8001" from a scan, the URL's host otherwise) become automatic. The
    # port may differ from the URL's: the URL could be changed without the name following.
    """
    UPDATE endpoints SET name = '' WHERE
        (substr(name, 1, instr(name, ' :') - 1)
            IN ('llama.cpp', 'LM Studio', 'Ollama', 'vLLM', 'TabbyAPI', 'KoboldCpp')
         AND substr(name, instr(name, ' :') + 2) GLOB '[0-9]*'
         AND substr(name, instr(name, ' :') + 2) NOT GLOB '*[^0-9]*')
        OR (instr(name, ':') > 1
         AND substr(name, instr(name, ':') + 1) GLOB '[0-9]*'
         AND substr(name, instr(name, ':') + 1) NOT GLOB '*[^0-9]*'
         AND instr(base_url || '/', '://' || substr(name, 1, instr(name, ':'))) > 0)
        OR name IN (
            substr(base_url, instr(base_url, '://') + 3),
            substr(base_url, instr(base_url, '://') + 3,
                   instr(substr(base_url, instr(base_url, '://') + 3), '/') - 1)
        );
    """,
    # Attached files move to the chat's folder (chat_files.py): `path` is the name there, and
    # `data` is empty. Without a data folder `path` stays null and `data` has the file.
    """
    ALTER TABLE attachments ADD COLUMN path TEXT;
    """,
    # The folder on the computer a chat works in ("Work in folder"), as an absolute path.
    """
    ALTER TABLE chats ADD COLUMN work_dir TEXT;
    """,
    # Skills switched on or off in a chat, by name; others follow Settings.
    """
    ALTER TABLE chats ADD COLUMN skills_json TEXT;
    """,
    # An attached document itself, by its name in the chat's folder; `path` is its text. Null
    # for other files, and for documents from before this, whose text alone was kept.
    """
    ALTER TABLE attachments ADD COLUMN document TEXT;
    """,
    # What replies did and when (lifecycle.py): phases, requests, tool calls, without content.
    """
    CREATE TABLE run_events (
        id INTEGER PRIMARY KEY,
        chat_id TEXT NOT NULL REFERENCES chats (id) ON DELETE CASCADE,
        message_id TEXT NOT NULL,
        at TEXT NOT NULL,
        event TEXT NOT NULL,
        data_json TEXT NOT NULL
    );
    CREATE INDEX run_events_message ON run_events (message_id);
    CREATE INDEX run_events_chat ON run_events (chat_id);
    """,
    # Ids of messages and replies that must not be made any more, however late the request comes:
    # a client was told so. Kept as long as the chat.
    """
    CREATE TABLE withdrawn (
        chat_id TEXT NOT NULL REFERENCES chats (id) ON DELETE CASCADE,
        id TEXT NOT NULL,
        PRIMARY KEY (chat_id, id)
    ) WITHOUT ROWID;
    """,
    # The one model an endpoint offers; empty: all that the server lists.
    """
    ALTER TABLE endpoints ADD COLUMN model TEXT NOT NULL DEFAULT '';
    """,
    # Several models instead of one, as a JSON list.
    """
    ALTER TABLE endpoints ADD COLUMN models_json TEXT NOT NULL DEFAULT '[]';
    UPDATE endpoints SET models_json = json_array(model) WHERE model != '';
    ALTER TABLE endpoints DROP COLUMN model;
    """,
    # The model decides which changes of the chat's files ask the user, as in a new chat
    # (chat_store.AUTO_TOOLS), unless they run without asking already.
    """
    UPDATE chats SET allow_tools_json = (
        WITH had AS (
            SELECT value FROM json_each(
                CASE WHEN allow_tools_json LIKE '[%' THEN allow_tools_json ELSE '[]' END)
        )
        SELECT json_group_array(value) FROM (
            SELECT value FROM had
            UNION ALL
            SELECT 'auto:' || value FROM json_each(
                '["write_file", "edit_file", "copy_file", "write_workbook", "edit_workbook",'
                || ' "format_workbook", "write_document"]')
            WHERE value NOT IN (SELECT value FROM had)
                AND 'auto:' || value NOT IN (SELECT value FROM had)
        )
    );
    """,
    # The same for acting in the browser.
    """
    UPDATE chats SET allow_tools_json = (
        WITH had AS (
            SELECT value FROM json_each(
                CASE WHEN allow_tools_json LIKE '[%' THEN allow_tools_json ELSE '[]' END)
        )
        SELECT json_group_array(value) FROM (
            SELECT value FROM had
            UNION ALL
            SELECT 'auto:' || value FROM json_each('["browser_act", "browser_save"]')
            WHERE value NOT IN (SELECT value FROM had)
                AND 'auto:' || value NOT IN (SELECT value FROM had)
        )
    );
    """,
]


_locks: WeakKeyDictionary[aiosqlite.Connection, asyncio.Lock] = WeakKeyDictionary()
# Who is writing.
_writers: WeakKeyDictionary[aiosqlite.Connection, asyncio.Task[Any] | None] = WeakKeyDictionary()


def lock_of(db: aiosqlite.Connection) -> asyncio.Lock:
    """Whoever writes holds this until it is committed: the whole app shares the connection, so
    another's commit or rollback would count for half of what is being written."""
    return _locks.setdefault(db, asyncio.Lock())


@contextlib.asynccontextmanager
async def writing(db: aiosqlite.Connection) -> AsyncIterator[None]:
    """All that is written in here, or nothing of it (also if it is cancelled)."""
    async with lock_of(db):
        _writers[db] = asyncio.current_task()
        try:
            yield
            await db.commit()
        except BaseException:
            await db.rollback()
            raise
        finally:
            del _writers[db]


@contextlib.asynccontextmanager
async def reading(db: aiosqlite.Connection) -> AsyncIterator[None]:
    """What is read in here is committed, and from one moment. The connection also sees what is
    still being written, which may be taken back; only the writer itself may read that."""
    if _writers.get(db) is asyncio.current_task():
        yield
        return
    async with lock_of(db):
        yield


async def connect(data_dir: Path | None) -> aiosqlite.Connection:
    """Open the database in `data_dir` (in memory when None) and bring its schema up to date."""
    path = ":memory:" if data_dir is None else str(data_dir / DB_FILENAME)
    db = await aiosqlite.connect(path)
    db.row_factory = aiosqlite.Row
    await db.execute("PRAGMA foreign_keys = ON")
    await db.execute("PRAGMA secure_delete = ON")
    if data_dir is not None:
        await db.execute("PRAGMA journal_mode = WAL")
        async with db.execute("PRAGMA user_version") as cur:
            row = await cur.fetchone()
        if row and 0 < row[0] < len(MIGRATIONS):
            await asyncio.to_thread(db_backups.before_upgrade, data_dir / DB_FILENAME, row[0])
    await migrate(db)
    return db


async def migrate(db: aiosqlite.Connection) -> None:
    async with db.execute("PRAGMA user_version") as cur:
        row = await cur.fetchone()
    version = row[0] if row else 0
    for i in range(version, len(MIGRATIONS)):
        await db.executescript(f"BEGIN;\n{MIGRATIONS[i]}\nPRAGMA user_version = {i + 1};\nCOMMIT;")
