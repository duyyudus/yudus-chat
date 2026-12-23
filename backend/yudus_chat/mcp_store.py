"""The `mcp_servers` table: MCP servers the app connects to for extra tools."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

import aiosqlite

from .chat_store import new_id, now
from .db import reading, writing

# Env and header values often hold tokens: the UI gets this instead, and sending it back
# keeps the saved value.
MASK = "********"
POLICIES = ("auto", "ask", "off")


@dataclass(slots=True)
class McpServer:
    id: str
    name: str
    transport: str  # 'stdio' | 'http'
    created_at: str
    command: str | None = None
    args: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    url: str | None = None
    headers: dict[str, str] = field(default_factory=dict)
    enabled: bool = True
    # Tool name (as the server names it) → 'auto' | 'ask' | 'off'. Missing means 'ask'.
    tool_policy: dict[str, str] = field(default_factory=dict)
    sort: int = 0

    def policy(self, tool: str) -> str:
        p = self.tool_policy.get(tool, "ask")
        return p if p in POLICIES else "ask"

    def to_json(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "transport": self.transport,
            "command": self.command,
            "args": self.args,
            "env": {k: MASK if v else "" for k, v in self.env.items()},
            "url": self.url,
            "headers": {k: MASK if v else "" for k, v in self.headers.items()},
            "enabled": self.enabled,
            "tool_policy": self.tool_policy,
            "created_at": self.created_at,
        }


def unmask(new: dict[str, str], old: dict[str, str]) -> dict[str, str]:
    """`MASK` as a value keeps the saved value for that key."""
    return {k: (old.get(k, "") if v == MASK else v) for k, v in new.items()}


def valid_name(name: str) -> str:
    """Server names prefix tool names (`server__tool`), so keep them short and plain."""
    name = re.sub(r"[^A-Za-z0-9_-]+", "-", name.strip()).strip("-")
    if not name:
        raise ValueError("Give the server a name (letters, digits, - or _)")
    return name[:40]


def _row(r: aiosqlite.Row) -> McpServer:
    return McpServer(
        id=r["id"],
        name=r["name"],
        transport=r["transport"],
        created_at=r["created_at"],
        command=r["command"],
        args=json.loads(r["args_json"] or "[]"),
        env=json.loads(r["env_json"] or "{}"),
        url=r["url"],
        headers=json.loads(r["headers_json"] or "{}"),
        enabled=bool(r["enabled"]),
        tool_policy=json.loads(r["tool_policy_json"] or "{}"),
        sort=r["sort"],
    )


async def list_all(db: aiosqlite.Connection) -> list[McpServer]:
    async with (
        reading(db),
        db.execute("SELECT * FROM mcp_servers ORDER BY sort, created_at") as cur,
    ):
        return [_row(r) for r in await cur.fetchall()]


async def get(db: aiosqlite.Connection, server_id: str) -> McpServer | None:
    async with (
        reading(db),
        db.execute("SELECT * FROM mcp_servers WHERE id = ?", (server_id,)) as cur,
    ):
        row = await cur.fetchone()
    return _row(row) if row else None


async def name_taken(db: aiosqlite.Connection, name: str, except_id: str | None = None) -> bool:
    async with (
        reading(db),
        db.execute(
            "SELECT 1 FROM mcp_servers WHERE lower(name) = lower(?) AND id != ?",
            (name, except_id or ""),
        ) as cur,
    ):
        return await cur.fetchone() is not None


async def save(db: aiosqlite.Connection, s: McpServer) -> McpServer:
    async with writing(db):
        await db.execute(
            "INSERT INTO mcp_servers (id, name, transport, command, args_json, env_json, url,"
            " headers_json, enabled, tool_policy_json, sort, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
            " ON CONFLICT (id) DO UPDATE SET name = excluded.name, transport = excluded.transport,"
            " command = excluded.command, args_json = excluded.args_json,"
            " env_json = excluded.env_json, url = excluded.url,"
            " headers_json = excluded.headers_json,"
            " enabled = excluded.enabled, tool_policy_json = excluded.tool_policy_json,"
            " sort = excluded.sort",
            (
                s.id,
                s.name,
                s.transport,
                s.command,
                json.dumps(s.args),
                json.dumps(s.env),
                s.url,
                json.dumps(s.headers),
                int(s.enabled),
                json.dumps(s.tool_policy),
                s.sort,
                s.created_at,
            ),
        )
    return s


async def create(db: aiosqlite.Connection, **fields: Any) -> McpServer:
    async with (
        reading(db),
        db.execute("SELECT COALESCE(MAX(sort), -1) + 1 FROM mcp_servers") as cur,
    ):
        row = await cur.fetchone()
    s = McpServer(id=new_id(), created_at=now(), sort=row[0] if row else 0, **fields)
    return await save(db, s)


async def delete(db: aiosqlite.Connection, server_id: str) -> None:
    async with writing(db):
        await db.execute("DELETE FROM mcp_servers WHERE id = ?", (server_id,))


def from_config(name: str, cfg: dict[str, Any]) -> dict[str, Any]:
    """One entry of the common `{"mcpServers": {name: {...}}}` shape, as McpServer fields."""
    if not isinstance(cfg, dict):
        raise ValueError(f"{name}: expected an object")
    url = cfg.get("url") or cfg.get("serverUrl")
    kind = str(cfg.get("type") or cfg.get("transport") or "").lower()
    if url or kind in ("http", "streamable-http", "streamable_http", "sse"):
        if not url:
            raise ValueError(f"{name}: an HTTP server needs a url")
        headers = cfg.get("headers") or {}
        return {
            "name": valid_name(name),
            "transport": "http",
            "url": str(url),
            "headers": {str(k): str(v) for k, v in dict(headers).items()},
            "enabled": not cfg.get("disabled", False),
        }
    command = cfg.get("command")
    if not command:
        raise ValueError(f"{name}: needs a command (stdio) or a url (HTTP)")
    args = cfg.get("args") or []
    env = cfg.get("env") or {}
    return {
        "name": valid_name(name),
        "transport": "stdio",
        "command": str(command),
        "args": [str(a) for a in args],
        "env": {str(k): str(v) for k, v in dict(env).items()},
        "enabled": not cfg.get("disabled", False),
    }
