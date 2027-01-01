"""Chats and their message trees.

Saved chats live in SQLite. Temporary chats live in a dict in this process only: they are
never written to the database or the logs, and disappear on restart or after sitting idle.
Both stores have the same methods, so the routes and the generation code don't care which
one a chat is in.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import sqlite3
import time
import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import aiosqlite

from .chat_files import WORKSPACE, ChatFiles, image_type, map_images, store_images, write_upload
from .db import lock_of, writing
from .db_backups import Backups
from .settle import to_end

log = logging.getLogger(__name__)

TEMP_IDLE_SECONDS = 2 * 60 * 60
EVENT_DAYS = 90  # the log of what replies did is kept this long

RunEvent = tuple[str, str, dict[str, Any]]  # (time, event, data)


def now() -> str:
    return datetime.now(UTC).isoformat()


def new_id() -> str:
    return uuid.uuid4().hex


@dataclass(slots=True)
class Message:
    id: str
    chat_id: str
    parent_id: str | None
    role: str  # system | user | assistant | tool
    content: Any  # OpenAI content: a string, or a list of parts
    created_at: str
    reasoning: str | None = None
    tool_calls: list[dict[str, Any]] | None = None
    tool_call_id: str | None = None
    tool_name: str | None = None
    model_id: str | None = None
    stats: dict[str, Any] | None = None

    def text(self) -> str:
        return content_text(self.content)

    def to_json(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "parent_id": self.parent_id,
            "role": self.role,
            "content": self.content,
            "reasoning": self.reasoning,
            "tool_calls": self.tool_calls,
            "tool_call_id": self.tool_call_id,
            "tool_name": self.tool_name,
            "model_id": self.model_id,
            "stats": self.stats,
            "created_at": self.created_at,
        }


@dataclass(frozen=True, slots=True)
class SideOf:
    """What a side chat is about: a passage of another chat's message, or all of it (no quote)."""

    chat_id: str
    message_id: str
    quote: str


# Tools that change the chat's files, and those that act in the browser: unless the user chooses
# otherwise, the model decides which of their calls to ask about.
AUTO_TOOLS = (
    "write_file",
    "edit_file",
    "copy_file",
    "write_workbook",
    "edit_workbook",
    "format_workbook",
    "write_document",
    "browser_act",
    "browser_save",
)


def default_permissions() -> list[str]:
    """`allow_tools` of a new chat."""
    return [f"auto:{name}" for name in AUTO_TOOLS]


@dataclass(slots=True)
class Chat:
    id: str
    title: str
    created_at: str
    updated_at: str
    endpoint_id: str | None = None
    model_id: str | None = None
    system_prompt: str | None = None
    params: dict[str, Any] = field(default_factory=dict)
    tools: dict[str, Any] | None = None
    # Skill name → on/off in this chat; skills not listed follow Settings (skills.py).
    skills: dict[str, bool] | None = None
    # Tools that run without asking in this chat ("Always allow in this chat").
    allow_tools: list[str] = field(default_factory=list)
    active_leaf_id: str | None = None
    pinned: bool = False
    # The folder on the computer this chat works in (work_dir.py). Saved chats only.
    work_dir: str | None = None
    temporary: bool = False
    # Set for a side chat (always temporary): see side.py.
    side: SideOf | None = None

    def to_json(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "endpoint_id": self.endpoint_id,
            "model_id": self.model_id,
            "system_prompt": self.system_prompt,
            "params": self.params,
            "tools": self.tools,
            "skills": self.skills,
            "allow_tools": self.allow_tools,
            "active_leaf_id": self.active_leaf_id,
            "pinned": self.pinned,
            "work_dir": self.work_dir,
            "temporary": self.temporary,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }

    def summary(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "model_id": self.model_id,
            "pinned": self.pinned,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


CHAT_FIELDS = (
    "title",
    "endpoint_id",
    "model_id",
    "system_prompt",
    "params",
    "tools",
    "skills",
    "allow_tools",
    "active_leaf_id",
    "pinned",
    "work_dir",
)

# Chat fields stored as JSON, and their columns.
JSON_COLUMNS = {
    "params": "params_json",
    "tools": "tools_json",
    "skills": "skills_json",
    "allow_tools": "allow_tools_json",
}


@dataclass(slots=True)
class Attachment:
    """A file attached to a user message: an image, a text file, or a document."""

    id: str
    chat_id: str
    name: str
    mime: str
    size: int
    data: bytes  # of a document its text, which is empty for a scan
    created_at: str
    # A document itself. Stored ones only have it when it's asked for, and scans always.
    document: bytes | None = None
    # The file's name in the chat's uploads folder, once stored there.
    stored: str = ""
    # A scan's first pages as data URLs, for models that see images (generation.py).
    pages: list[str] = field(default_factory=list)

    @property
    def is_image(self) -> bool:
        return self.mime.startswith("image/")

    def meta(self) -> dict[str, Any]:
        """The content part a message keeps for it (the file itself is stored apart)."""
        return {
            "type": "attachment",
            "id": self.id,
            "name": self.name,
            "mime": self.mime,
            "size": self.size,
        }


def attachment_ids(content: Any) -> list[str]:
    if not isinstance(content, list):
        return []
    return [
        str(p["id"])
        for p in content
        if isinstance(p, dict) and p.get("type") == "attachment" and p.get("id")
    ]


def content_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            p.get("text", "") for p in content if isinstance(p, dict) and p.get("type") == "text"
        )
    return ""


def path_to(messages: list[Message], leaf_id: str | None) -> list[Message]:
    """The conversation ending at `leaf_id`, root first. Empty if the leaf isn't there."""
    by_id = {m.id: m for m in messages}
    path: list[Message] = []
    node = by_id.get(leaf_id) if leaf_id else None
    seen: set[str] = set()
    while node is not None and node.id not in seen:
        seen.add(node.id)
        path.append(node)
        node = by_id.get(node.parent_id) if node.parent_id else None
    path.reverse()
    return path


def fork_title(title: str, taken: set[str]) -> str:
    """`title (fork)`, or `(fork 2)`… if there is such a chat. A fork's fork counts on."""
    if not title:
        return ""  # it gets one with its next message
    base = re.sub(r" \(fork(?: \d+)?\)$", "", title)[:180]
    name, n = f"{base} (fork)", 2
    while name in taken:
        name, n = f"{base} (fork {n})", n + 1
    return name


def _dumps(v: Any) -> str | None:
    return None if v is None else json.dumps(v, ensure_ascii=False)


def _loads(v: str | None) -> Any:
    return None if v is None else json.loads(v)


# --- SQLite ----------------------------------------------------------------------------


def _chat_row(r: aiosqlite.Row) -> Chat:
    return Chat(
        id=r["id"],
        title=r["title"],
        created_at=r["created_at"],
        updated_at=r["updated_at"],
        endpoint_id=r["endpoint_id"],
        model_id=r["model_id"],
        system_prompt=r["system_prompt"],
        params=_loads(r["params_json"]) or {},
        tools=_loads(r["tools_json"]),
        skills=_loads(r["skills_json"]),
        allow_tools=_loads(r["allow_tools_json"]) or [],
        active_leaf_id=r["active_leaf_id"],
        pinned=bool(r["pinned"]),
        work_dir=r["work_dir"],
    )


def _message_row(r: aiosqlite.Row) -> Message:
    return Message(
        id=r["id"],
        chat_id=r["chat_id"],
        parent_id=r["parent_id"],
        role=r["role"],
        content=_loads(r["content_json"]),
        created_at=r["created_at"],
        reasoning=r["reasoning"],
        tool_calls=_loads(r["tool_calls_json"]),
        tool_call_id=r["tool_call_id"],
        tool_name=r["tool_name"],
        model_id=r["model_id"],
        stats=_loads(r["stats_json"]),
    )


def fts_query(q: str) -> str | None:
    """Each word as a quoted prefix term, all required: `uv pip` → `"uv"* "pip"*`."""
    words = re.findall(r"\w+", q)
    return " ".join(f'"{w}"*' for w in words) if words else None


def _like(q: str) -> str:
    return "%" + re.sub(r"([\\%_])", r"\\\1", q) + "%"


class MessageExistsError(Exception):
    """There is a message with this id already."""


class WithdrawnError(Exception):
    """The message must not be made any more (`withdraw`)."""


class ChatGoneError(Exception):
    """The chat was deleted meanwhile."""


def _seen_in(folder: Path) -> str:
    """How the files in `folder` begin in `meta.seen`."""
    return os.path.normcase(os.path.realpath(folder)) + os.sep


def _moved_seen(
    rounds: list[dict[str, Any]] | None, old: str, new: str
) -> list[dict[str, Any]] | None:
    """Tool rounds with the files the model saw in the folder `old` (`meta.seen`, tools/files.py)
    as files in `new`: so it is noticed there too when one isn't as the model knows it."""

    def call(c: Any) -> Any:
        seen = (c.get("meta") or {}).get("seen") if isinstance(c, dict) else None
        if not (isinstance(seen, list) and len(seen) == 2 and str(seen[0]).startswith(old)):
            return c
        return {**c, "meta": {**c["meta"], "seen": [new + seen[0][len(old) :], seen[1]]}}

    return rounds and [{**r, "calls": [call(c) for c in r.get("calls") or []]} for r in rounds]


class SqliteChats:
    def __init__(
        self,
        db: aiosqlite.Connection,
        backups: Backups | None = None,
        files: ChatFiles | None = None,
    ) -> None:
        self.db = db
        self.backups = backups  # copies of the database: deleted chats go from them too
        self.files = files  # the chats' folders; None keeps files in the database (tests)
        self.lock = lock_of(db)

    async def list(self, q: str | None = None) -> list[Chat]:
        q = (q or "").strip()
        if not q:
            sql, args = "SELECT * FROM chats ORDER BY pinned DESC, updated_at DESC", ()
        else:
            match = fts_query(q)
            sql = "SELECT * FROM chats WHERE title LIKE ? ESCAPE '\\'"
            args: tuple[Any, ...] = (_like(q),)
            if match:
                sql += " OR id IN (SELECT chat_id FROM messages_fts WHERE messages_fts MATCH ?)"
                args = (*args, match)
            sql += " ORDER BY pinned DESC, updated_at DESC"
        async with self.lock, self.db.execute(sql, args) as cur:
            return [_chat_row(r) for r in await cur.fetchall()]

    async def get(self, chat_id: str) -> Chat | None:
        async with self.lock:
            return await self._get(chat_id)

    async def _get(self, chat_id: str) -> Chat | None:
        async with self.db.execute("SELECT * FROM chats WHERE id = ?", (chat_id,)) as cur:
            row = await cur.fetchone()
        return _chat_row(row) if row else None

    async def create(self, chat: Chat) -> Chat:
        async with writing(self.db):
            await self._insert_chat(chat)
        return chat

    async def _insert_chat(self, chat: Chat) -> None:
        await self.db.execute(
            "INSERT INTO chats (id, title, endpoint_id, model_id, system_prompt, params_json,"
            " tools_json, skills_json, allow_tools_json, active_leaf_id, pinned, work_dir,"
            " created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                chat.id,
                chat.title,
                chat.endpoint_id,
                chat.model_id,
                chat.system_prompt,
                _dumps(chat.params or {}),
                _dumps(chat.tools),
                _dumps(chat.skills),
                _dumps(chat.allow_tools or []),
                chat.active_leaf_id,
                chat.pinned,
                chat.work_dir,
                chat.created_at,
                chat.updated_at,
            ),
        )

    async def update(
        self, chat_id: str, *, touch: bool = False, newest: str | None = None, **fields: Any
    ) -> Chat | None:
        """`newest`: `active_leaf_id` counts only if no message is newer than this one. If this
        fails, also in reading the chat again, nothing is changed."""
        changes = {k: v for k, v in fields.items() if k in CHAT_FIELDS}
        leaf = changes.pop("active_leaf_id", None) if newest else None
        cols = {
            JSON_COLUMNS.get(k, k): (_dumps(v) if k in JSON_COLUMNS else v)
            for k, v in changes.items()
        }
        if touch:
            cols["updated_at"] = now()
        if not cols and leaf is None:
            return await self.get(chat_id)
        async with writing(self.db):
            if cols:
                sets = ", ".join(f"{k} = ?" for k in cols)
                await self.db.execute(
                    f"UPDATE chats SET {sets} WHERE id = ?", (*cols.values(), chat_id)
                )
            if leaf is not None:
                await self.db.execute(
                    "UPDATE chats SET active_leaf_id = ? WHERE id = ? AND NOT EXISTS (SELECT 1"
                    " FROM messages WHERE chat_id = ? AND created_at >"
                    " (SELECT created_at FROM messages WHERE chat_id = ? AND id = ?))",
                    (leaf, chat_id, chat_id, chat_id, newest),
                )
            return await self._get(chat_id)

    # Chats and messages are read under the lock: the connection also sees what isn't committed
    # yet, and may never be.
    async def messages(self, chat_id: str) -> list[Message]:
        sql = "SELECT * FROM messages WHERE chat_id = ? ORDER BY created_at, rowid"
        async with self.lock, self.db.execute(sql, (chat_id,)) as cur:
            return [_message_row(r) for r in await cur.fetchall()]

    async def message(self, chat_id: str, message_id: str) -> Message | None:
        sql = "SELECT * FROM messages WHERE chat_id = ? AND id = ?"
        async with self.lock, self.db.execute(sql, (chat_id, message_id)) as cur:
            row = await cur.fetchone()
        return _message_row(row) if row else None

    async def add_message(self, msg: Message, *, make_active: bool = True) -> None:
        """Raises MessageExistsError if its id is taken, in whichever chat, and WithdrawnError if
        it was withdrawn."""
        async with writing(self.db):
            if await self._is_withdrawn(msg.chat_id, msg.id):
                raise WithdrawnError
            try:
                await self._insert_message(msg)
            except sqlite3.IntegrityError as exc:
                if "messages.id" in str(exc):
                    raise MessageExistsError from None
                raise
            if make_active:
                await self.db.execute(
                    "UPDATE chats SET active_leaf_id = ?, updated_at = ? WHERE id = ?",
                    (msg.id, now(), msg.chat_id),
                )

    async def withdraw(self, chat_id: str, message_id: str) -> bool:
        """See to it that no message is ever added with this id. False if there is one."""
        async with writing(self.db):
            sql = "SELECT 1 FROM messages WHERE chat_id = ? AND id = ?"
            async with self.db.execute(sql, (chat_id, message_id)) as cur:
                if await cur.fetchone():
                    return False
            await self._withdraw(chat_id, message_id)
        return True

    async def _withdraw(self, chat_id: str, message_id: str) -> None:
        await self.db.execute(
            "INSERT OR IGNORE INTO withdrawn (chat_id, id) SELECT id, ? FROM chats WHERE id = ?",
            (message_id, chat_id),
        )

    async def is_withdrawn(self, chat_id: str, message_id: str) -> bool:
        async with self.lock:
            return await self._is_withdrawn(chat_id, message_id)

    async def _is_withdrawn(self, chat_id: str, message_id: str) -> bool:
        sql = "SELECT 1 FROM withdrawn WHERE chat_id = ? AND id = ?"
        async with self.db.execute(sql, (chat_id, message_id)) as cur:
            return await cur.fetchone() is not None

    async def _insert_message(self, msg: Message) -> None:
        await self.db.execute(
            "INSERT INTO messages (id, chat_id, parent_id, role, content_json, reasoning,"
            " tool_calls_json, tool_call_id, tool_name, model_id, stats_json, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                msg.id,
                msg.chat_id,
                msg.parent_id,
                msg.role,
                _dumps(msg.content),
                msg.reasoning,
                _dumps(msg.tool_calls),
                msg.tool_call_id,
                msg.tool_name,
                msg.model_id,
                _dumps(msg.stats),
                msg.created_at,
            ),
        )
        await self._index(msg)

    async def _index(self, msg: Message) -> None:
        await self.db.execute("DELETE FROM messages_fts WHERE message_id = ?", (msg.id,))
        text = msg.text() if msg.role in ("user", "assistant") else ""
        if text.strip():
            await self.db.execute(
                "INSERT INTO messages_fts (text, chat_id, message_id) VALUES (?, ?, ?)",
                (text, msg.chat_id, msg.id),
            )

    async def save_messages(self, messages: list[Message]) -> None:
        """Write the stats of several messages of a chat back, all of them or none. In one
        statement: others who use this connection could commit between two."""
        if not messages:
            return
        async with writing(self.db):
            await self._save_stats(messages)
            await self.db.execute(
                "UPDATE chats SET updated_at = ? WHERE id = ?", (now(), messages[0].chat_id)
            )

    async def _save_stats(self, messages: list[Message]) -> None:
        stats = json.dumps({m.id: _dumps(m.stats) for m in messages})
        await self.db.execute(
            "UPDATE messages SET stats_json ="
            " (SELECT value FROM json_each(?) WHERE key = messages.id)"
            " WHERE chat_id = ? AND id IN (SELECT key FROM json_each(?))",
            (stats, messages[0].chat_id, stats),
        )

    async def bookmark(self, chat_id: str, message_id: str, on: bool) -> bool:
        """Mark a user message, or unmark it. Only that is written: the chat isn't newer for it.
        False if there is no such message."""
        change = (
            "json_set(coalesce(stats_json, '{}'), '$.bookmarked', json('true'))"
            if on
            else "json_remove(stats_json, '$.bookmarked')"
        )
        async with writing(self.db):
            cur = await self.db.execute(
                f"UPDATE messages SET stats_json = {change}"
                " WHERE id = ? AND chat_id = ? AND role = 'user'",
                (message_id, chat_id),
            )
        return cur.rowcount > 0

    async def save_message(self, msg: Message) -> None:
        """Write a message's content, reasoning and stats back (after a reply finishes)."""
        async with writing(self.db):
            cur = await self.db.execute(
                "UPDATE messages SET content_json = ?, reasoning = ?, tool_calls_json = ?,"
                " model_id = ?, stats_json = ? WHERE id = ? AND chat_id = ?",
                (
                    _dumps(msg.content),
                    msg.reasoning,
                    _dumps(msg.tool_calls),
                    msg.model_id,
                    _dumps(msg.stats),
                    msg.id,
                    msg.chat_id,
                ),
            )
            if cur.rowcount == 0:
                return  # the chat was deleted meanwhile: don't index text for it
            await self._index(msg)
            await self.db.execute(
                "UPDATE chats SET updated_at = ? WHERE id = ?", (now(), msg.chat_id)
            )

    async def add_events(self, msg: Message, events: list[RunEvent]) -> None:
        """Add to the log of what a reply did (lifecycle.py)."""
        async with writing(self.db):
            # Nothing for a chat that was deleted meanwhile.
            await self.db.executemany(
                "INSERT INTO run_events (chat_id, message_id, at, event, data_json)"
                " SELECT id, ?, ?, ?, ? FROM chats WHERE id = ?",
                [(msg.id, at, event, _dumps(data), msg.chat_id) for at, event, data in events],
            )

    async def events(self, chat_id: str, message_id: str) -> list[RunEvent]:
        async with self.db.execute(
            "SELECT at, event, data_json FROM run_events WHERE chat_id = ? AND message_id = ?"
            " ORDER BY id",
            (chat_id, message_id),
        ) as cur:
            return [(r["at"], r["event"], _loads(r["data_json"])) for r in await cur.fetchall()]

    async def forget_events(self, days: int = EVENT_DAYS) -> None:
        """Delete log entries older than `days`."""
        before = (datetime.now(UTC) - timedelta(days=days)).isoformat(timespec="milliseconds")
        try:
            async with writing(self.db):
                await self.db.execute("DELETE FROM run_events WHERE at < ?", (before,))
        except aiosqlite.Error as exc:  # no reason for the app not to start
            log.warning("Couldn't tidy the log of replies: %s", exc)

    async def add_attachment(self, a: Attachment) -> None:
        async with writing(self.db):
            await self._insert_attachment(a)

    async def _insert_attachment(self, a: Attachment) -> None:
        path, document, data = None, None, a.data
        if self.files:
            folder = self.files.uploads(a.chat_id)
            path = await asyncio.to_thread(write_upload, folder, a.name, a.mime, a.data)
            if a.document is not None:
                document = await asyncio.to_thread(write_upload, folder, a.name, "", a.document)
            data = b""
        await self.db.execute(
            "INSERT INTO attachments (id, chat_id, name, mime, size, data, path, document,"
            " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (a.id, a.chat_id, a.name, a.mime, a.size, data, path, document, a.created_at),
        )

    async def attachments(
        self, chat_id: str, ids: list[str] | None = None, documents: bool = False
    ) -> list[Attachment]:
        """The chat's attachments (all, or just `ids`), without those whose file is gone.
        `documents`: with the documents themselves, not only their text."""
        sql, args = "SELECT * FROM attachments WHERE chat_id = ?", [chat_id]
        if ids is not None:
            if not ids:
                return []
            sql += f" AND id IN ({','.join('?' * len(ids))})"
            args += ids
        async with self.lock, self.db.execute(sql + " ORDER BY created_at, rowid", args) as cur:
            rows = await cur.fetchall()
        out = []
        for r in rows:
            data, document, stored = bytes(r["data"]), None, r["document"] or r["path"] or ""
            if r["path"] and self.files:
                folder = self.files.uploads(chat_id)
                try:
                    data = await asyncio.to_thread((folder / r["path"]).read_bytes)
                except OSError:
                    continue
                if r["document"] and (documents or not data):
                    try:
                        document = await asyncio.to_thread((folder / r["document"]).read_bytes)
                    except OSError:
                        if not data:
                            continue
                        stored = r["path"]
            out.append(
                Attachment(
                    id=r["id"],
                    chat_id=r["chat_id"],
                    name=r["name"],
                    mime=r["mime"],
                    size=r["size"],
                    data=data,
                    created_at=r["created_at"],
                    document=document,
                    stored=stored,
                )
            )
        return out

    async def import_chat(
        self,
        chat: Chat,
        messages: list[Message],
        attachments: list[Attachment] | None = None,
        withdrawn: Iterable[str] = (),
    ) -> None:
        """Write a whole chat at once (keeping a temporary chat, importing a backup)."""
        inserted = False
        try:
            async with writing(self.db):
                await self._insert_chat(replace(chat, temporary=False))
                inserted = True
                for m in messages:
                    if self.files:
                        folder = self.files.folder(chat.id)
                        rounds = await asyncio.to_thread(
                            map_images, m.tool_calls, lambda i, f=folder: store_images(f, i)
                        )
                        m = replace(m, tool_calls=rounds)
                    await self._insert_message(m)
                for a in attachments or []:
                    await self._insert_attachment(a)
                for message_id in withdrawn:
                    await self._withdraw(chat.id, message_id)
        except BaseException:
            if self.files and inserted:  # else the folder is another chat's
                self.files.delete([chat.id])
            raise

    async def fork(self, source: Chat, path: list[Message]) -> Chat:
        """A new chat with copies of these messages of `source` (root first), its settings, and
        the files they are about. Tools allowed in `source` ask again. The copies of files for
        undo stay with `source`, so its replies are marked as `forked`. Raises ChatGoneError if
        `source` is deleted before this is done."""
        from . import folder_context  # its imports lead back here

        ids = {m.id: new_id() for m in path}
        files = {i: new_id() for m in path for i in attachment_ids(m.content)}
        images: list[str] = []

        def note(found: list[Any]) -> list[Any]:
            names = [i.get("file") for i in found if isinstance(i, dict)]
            images.extend(n for n in names if image_type(n))
            return found

        def content(c: Any) -> Any:
            if not attachment_ids(c):
                return c
            return [
                {**p, "id": files[str(p["id"])]}
                if isinstance(p, dict) and p.get("type") == "attachment" and p.get("id")
                else p
                for p in c
            ]

        ts = now()
        chat = replace(
            source,
            id=new_id(),
            created_at=ts,
            updated_at=ts,
            allow_tools=default_permissions(),
            pinned=False,
            active_leaf_id=ids[path[-1].id],
        )
        here = there = ""
        if self.files:
            here, there = (_seen_in(self.files.folder(i) / WORKSPACE) for i in (source.id, chat.id))
        messages = []
        for m in path:
            map_images(m.tool_calls, note)
            messages.append(
                replace(
                    m,
                    id=ids[m.id],
                    chat_id=chat.id,
                    parent_id=ids.get(m.parent_id or ""),
                    content=content(m.content),
                    tool_calls=_moved_seen(m.tool_calls, here, there) if here else m.tool_calls,
                    stats={**(m.stats or {}), "forked": True} if m.role == "assistant" else m.stats,
                )
            )
        try:
            if self.files:
                sql = "SELECT id, path, document FROM attachments WHERE chat_id = ?"
                async with self.lock, self.db.execute(sql, (source.id,)) as cur:
                    rows = [r for r in await cur.fetchall() if r["id"] in files]
                uploads = [n for r in rows for n in (r["path"], r["document"]) if n]
                old, new = self.files.folder(source.id), self.files.folder(chat.id)
                await to_end(self.files.fork, source.id, chat.id, uploads, images)
                await to_end(folder_context.fork, old, new, ids)
            async with writing(self.db):
                # Deleting takes a chat from the database before its files: if it is here now, all
                # its files were there to copy.
                latest = await self._get(source.id)
                if latest is None:
                    raise ChatGoneError
                async with self.db.execute("SELECT title FROM chats") as cur:
                    chat.title = fork_title(latest.title, {r[0] for r in await cur.fetchall()})
                await self._insert_chat(chat)
                for m in messages:
                    await self._insert_message(m)
                for old_id, file_id in files.items():
                    await self.db.execute(
                        "INSERT INTO attachments (id, chat_id, name, mime, size, data, path,"
                        " document, created_at) SELECT ?, ?, name, mime, size, data, path,"
                        " document, created_at FROM attachments WHERE id = ? AND chat_id = ?",
                        (file_id, chat.id, old_id, source.id),
                    )
        except BaseException:
            if self.files:
                self.files.delete([chat.id])
            raise
        return chat

    async def delete(self, ids: list[str]) -> list[str]:
        """Delete chats with their messages, in one transaction. Returns the ids that existed."""
        if not ids:
            return []
        marks = ",".join("?" * len(ids))
        async with writing(self.db):
            async with self.db.execute(f"SELECT id FROM chats WHERE id IN ({marks})", ids) as cur:
                found = [r[0] for r in await cur.fetchall()]
            if found:
                fm = ",".join("?" * len(found))
                for table, col in (
                    ("run_events", "chat_id"),
                    ("withdrawn", "chat_id"),
                    ("messages_fts", "chat_id"),
                    ("messages", "chat_id"),
                    ("attachments", "chat_id"),
                ):
                    await self.db.execute(f"DELETE FROM {table} WHERE {col} IN ({fm})", found)
                await self.db.execute(f"DELETE FROM chats WHERE id IN ({fm})", found)
        if found and self.files:
            await asyncio.to_thread(self.files.delete, found)
        if found and self.backups:
            await self.backups.forget(found)
        return found

    async def delete_all(self) -> int:
        async with writing(self.db):
            async with self.db.execute("SELECT id FROM chats") as cur:
                ids = [r[0] for r in await cur.fetchall()]
            await self.db.execute("DELETE FROM run_events")
            await self.db.execute("DELETE FROM withdrawn")
            await self.db.execute("DELETE FROM messages_fts")
            await self.db.execute("DELETE FROM attachments")
            await self.db.execute("DELETE FROM messages")
            await self.db.execute("DELETE FROM chats")
        if self.files:
            await asyncio.to_thread(self.files.delete, ids)
        if self.backups:
            await self.backups.forget(None)
        return len(ids)


# --- in memory (temporary chats) --------------------------------------------------------


@dataclass(slots=True)
class _TempChat:
    chat: Chat
    messages: dict[str, Message] = field(default_factory=dict)
    attachments: dict[str, Attachment] = field(default_factory=dict)
    withdrawn: set[str] = field(default_factory=set)
    last_used: float = field(default_factory=time.monotonic)


class MemoryChats:
    """Temporary chats. Dropped after TEMP_IDLE_SECONDS without use (checked on every call).

    Side chats don't expire: they stay until their popup is closed or their chat goes.
    """

    def __init__(self, idle_seconds: float = TEMP_IDLE_SECONDS) -> None:
        self.idle_seconds = idle_seconds
        self._chats: dict[str, _TempChat] = {}

    def _sweep(self) -> None:
        cutoff = time.monotonic() - self.idle_seconds
        idle = [cid for cid, t in self._chats.items() if t.last_used < cutoff and not t.chat.side]
        for cid in [*idle, *self.sides_of(idle)]:
            del self._chats[cid]

    def sides_of(self, chat_ids: Iterable[str]) -> list[str]:
        """The side chats about these chats."""
        ids = set(chat_ids)
        return [cid for cid, t in self._chats.items() if t.chat.side and t.chat.side.chat_id in ids]

    def _entry(self, chat_id: str) -> _TempChat | None:
        self._sweep()
        entry = self._chats.get(chat_id)
        if entry:
            entry.last_used = time.monotonic()
        return entry

    def withdrawn(self, chat_id: str) -> set[str]:
        entry = self._entry(chat_id)
        return set(entry.withdrawn) if entry else set()

    def __contains__(self, chat_id: str) -> bool:
        return self._entry(chat_id) is not None

    async def get(self, chat_id: str) -> Chat | None:
        entry = self._entry(chat_id)
        return replace(entry.chat) if entry else None

    async def create(self, chat: Chat) -> Chat:
        self._sweep()
        chat = replace(chat, temporary=True)
        self._chats[chat.id] = _TempChat(chat=chat)
        return replace(chat)

    async def update(
        self, chat_id: str, *, touch: bool = False, newest: str | None = None, **fields: Any
    ) -> Chat | None:
        entry = self._entry(chat_id)
        if not entry:
            return None
        known = entry.messages.get(newest) if newest else None
        if known and any(m.created_at > known.created_at for m in entry.messages.values()):
            fields.pop("active_leaf_id", None)
        for k, v in fields.items():
            if k in CHAT_FIELDS:
                setattr(entry.chat, k, v)
        if touch:
            entry.chat.updated_at = now()
        return replace(entry.chat)

    async def messages(self, chat_id: str) -> list[Message]:
        entry = self._entry(chat_id)
        return [replace(m) for m in entry.messages.values()] if entry else []

    async def message(self, chat_id: str, message_id: str) -> Message | None:
        entry = self._entry(chat_id)
        m = entry.messages.get(message_id) if entry else None
        return replace(m) if m else None

    async def add_message(self, msg: Message, *, make_active: bool = True) -> None:
        entry = self._entry(msg.chat_id)
        if not entry:
            return
        if msg.id in entry.withdrawn:
            raise WithdrawnError
        if msg.id in entry.messages:
            raise MessageExistsError
        entry.messages[msg.id] = replace(msg)
        if make_active:
            entry.chat.active_leaf_id = msg.id
            entry.chat.updated_at = now()

    async def withdraw(self, chat_id: str, message_id: str) -> bool:
        entry = self._entry(chat_id)
        if entry and message_id in entry.messages:
            return False
        if entry:
            entry.withdrawn.add(message_id)
        return True

    async def is_withdrawn(self, chat_id: str, message_id: str) -> bool:
        entry = self._entry(chat_id)
        return entry is not None and message_id in entry.withdrawn

    async def save_messages(self, messages: list[Message]) -> None:
        for m in messages:
            await self.save_message(m)

    async def bookmark(self, chat_id: str, message_id: str, on: bool) -> bool:
        entry = self._entry(chat_id)
        msg = entry.messages.get(message_id) if entry else None
        if msg is None or msg.role != "user":
            return False
        stats = {k: v for k, v in (msg.stats or {}).items() if k != "bookmarked"}
        msg.stats = {**stats, "bookmarked": True} if on else stats
        return True

    async def save_message(self, msg: Message) -> None:
        entry = self._entry(msg.chat_id)
        if entry and msg.id in entry.messages:
            entry.messages[msg.id] = replace(msg)
            entry.chat.updated_at = now()

    async def add_events(self, msg: Message, events: list[RunEvent]) -> None:
        pass  # nothing is kept of a temporary chat

    async def events(self, chat_id: str, message_id: str) -> list[RunEvent]:
        return []

    async def add_attachment(self, a: Attachment) -> None:
        entry = self._entry(a.chat_id)
        if entry:
            entry.attachments[a.id] = a

    async def attachments(
        self, chat_id: str, ids: list[str] | None = None, documents: bool = False
    ) -> list[Attachment]:
        entry = self._entry(chat_id)
        if not entry:
            return []
        # Copies: a reply gives them names and pages of its own.
        if ids is None:
            return [replace(a) for a in entry.attachments.values()]
        return [replace(entry.attachments[i]) for i in ids if i in entry.attachments]

    async def delete(self, ids: list[str]) -> list[str]:
        return [cid for cid in ids if self._chats.pop(cid, None) is not None]

    def pop(self, chat_id: str) -> tuple[Chat, list[Message], list[Attachment]] | None:
        entry = self._chats.pop(chat_id, None)
        if not entry:
            return None
        return entry.chat, list(entry.messages.values()), list(entry.attachments.values())

    def entry(self, chat_id: str) -> _TempChat:
        return self._chats[chat_id]

    def put_back(self, entry: _TempChat) -> None:
        self._chats[entry.chat.id] = entry


class Chats:
    """Both stores behind one lookup: temporary chats first, then saved ones."""

    def __init__(
        self,
        db: aiosqlite.Connection,
        idle_seconds: float = TEMP_IDLE_SECONDS,
        backups: Backups | None = None,
        files: ChatFiles | None = None,
    ) -> None:
        self.files = files
        self.saved = SqliteChats(db, backups, files)
        self.temp = MemoryChats(idle_seconds)
        # Temporary chats on their way to being saved, which are in neither place.
        self._keeping: dict[str, asyncio.Future[None]] = {}
        # The latest try to keep each chat that failed (routes/chats.py).
        self.attempts: dict[str, int] = {}
        # By chat: the last change of its settings from each client.
        self.edits: dict[str, dict[str, int]] = {}

    async def moved(self, chat_id: str) -> None:
        """Wait until the chat isn't on its way from one place to the other."""
        while moving := self._keeping.get(chat_id):
            await asyncio.wait({moving})

    async def find(self, chat_id: str) -> tuple[SqliteChats | MemoryChats, Chat] | None:
        await self.moved(chat_id)
        if chat_id in self.temp:
            chat = await self.temp.get(chat_id)
            if chat:
                return self.temp, chat
        chat = await self.saved.get(chat_id)
        return (self.saved, chat) if chat else None

    async def create(
        self,
        *,
        chat_id: str | None = None,
        temporary: bool = False,
        side: SideOf | None = None,
        **fields: Any,
    ) -> Chat:
        ts, title = now(), fields.pop("title", "") or ""
        chat = Chat(id=chat_id or new_id(), title=title, created_at=ts, updated_at=ts)
        if side:
            chat.side, temporary = side, True
        for k, v in fields.items():
            if k in CHAT_FIELDS and v is not None:
                setattr(chat, k, v)
        return await (self.temp if temporary else self.saved).create(chat)

    async def keep(self, chat_id: str) -> Chat | None:
        """Move a temporary chat into SQLite. To be finished once begun, with the chat claimed.
        If it fails, the chat is in `temp` again."""
        if chat_id not in self.temp:
            return None
        entry = self.temp.entry(chat_id)
        withdrawn = self.temp.withdrawn(chat_id)
        popped = self.temp.pop(chat_id)
        if popped is None:
            return None
        chat, messages, attachments = popped
        chat.updated_at = now()
        done = self._keeping[chat_id] = asyncio.get_running_loop().create_future()
        try:
            await self.saved.import_chat(chat, messages, attachments, withdrawn)
        except BaseException:
            self.temp.put_back(entry)  # it is nowhere else
            raise
        finally:
            del self._keeping[chat_id]
            done.set_result(None)
        self.attempts.pop(chat_id, None)
        # Not read again: that could fail, though the chat is saved.
        return replace(chat, temporary=False)

    async def delete(self, ids: list[str]) -> list[str]:
        """Delete chats, and the side chats about them. Returns those of `ids` that existed."""
        await self.temp.delete(self.temp.sides_of(ids))
        gone = await self.temp.delete(ids)
        rest = [i for i in ids if i not in gone]
        return gone + await self.saved.delete(rest)
