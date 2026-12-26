"""The `settings` table: app-wide defaults, one JSON value per key."""

from __future__ import annotations

import json
from typing import Any

import aiosqlite

from .db import reading, writing

DEFAULTS: dict[str, Any] = {
    # Used by chats whose own system prompt is unset. `{date}` becomes today's date.
    "system_prompt": "",
    # Sampling defaults (temperature, top_p, …). Unset keys use the server's own defaults.
    "params": {},
    # Name new chats with a short title written by the model.
    "auto_title": True,
    # Ask before leaving a temporary chat that has messages.
    "confirm_temp_leave": True,
    # Tools available app-wide, by name (missing = available). Chats switch them on and off.
    "tools_enabled": {},
    # Tool rounds per reply before the model must answer without tools.
    "max_tool_rounds": 8,
    # The same for chats with a working folder, where one task takes many rounds, and for helpers.
    "max_folder_rounds": 100,
    # Helper agents (helper.py) of a reply that work at the same time. More than the model's
    # server takes at once only wait for each other there.
    "helpers_at_once": 4,
    # Tool results longer than this many characters are cut off.
    "tool_result_limit": 12_000,
    # web_search options.
    "search": {"max_results": 5, "region": "wt-wt", "safesearch": "moderate"},
    # Also read tool calls the model writes as `<tool_call>{json}</tool_call>` text.
    "text_tool_calls": False,
    # Built-in tools: "ask" before each run or run "auto"matically. Missing = the tool's default
    # (run_python asks; web_search and fetch_page don't).
    "tool_approval": {},
    # run_python: time limit in seconds, and packages for its venv (space-separated).
    "run_python": {"timeout": 1800, "packages": ""},
    # run_command: the shell ("auto": PowerShell on Windows, bash elsewhere; "git-bash") and
    # the time limit in seconds when the model doesn't give one, and whether git's read-only
    # commands (tools/git_read.py) run without asking.
    "run_command": {"shell": "auto", "timeout": 120, "git_unasked": True},
    # Skills (skills.py) the model isn't told about, by name.
    "skills_off": [],
    # Seconds to wait for a model's first token (it may be loading, or reading a long prompt),
    # and then between chunks of its reply before giving up.
    "timeouts": {"first_token": 600, "between_tokens": 180},
    # Connect to the MCP servers (each server also has its own switch).
    "mcp_enabled": False,
}


async def get_all(db: aiosqlite.Connection) -> dict[str, Any]:
    values = dict(DEFAULTS)
    async with reading(db), db.execute("SELECT key, value_json FROM settings") as cur:
        for row in await cur.fetchall():
            if row["key"] in DEFAULTS:
                values[row["key"]] = json.loads(row["value_json"])
    return values


# The user's keys for search services, under their own name in the table. Not in DEFAULTS, so
# that `get_all` (sent to the frontend and written to backups) never includes them.
SEARCH_KEYS = "search_keys"


async def search_keys(db: aiosqlite.Connection) -> dict[str, str]:
    async with (
        reading(db),
        db.execute("SELECT value_json FROM settings WHERE key = ?", (SEARCH_KEYS,)) as cur,
    ):
        row = await cur.fetchone()
    return json.loads(row["value_json"]) if row else {}


async def for_reply(db: aiosqlite.Connection) -> dict[str, Any]:
    """All a reply goes by, as it was at one moment."""
    async with reading(db), db.execute("SELECT key, value_json FROM settings") as cur:
        saved = {r["key"]: json.loads(r["value_json"]) for r in await cur.fetchall()}
    known = {k: v for k, v in saved.items() if k in DEFAULTS}
    return {**DEFAULTS, **known, SEARCH_KEYS: saved.get(SEARCH_KEYS, {})}


async def put_search_keys(db: aiosqlite.Connection, changes: dict[str, str]) -> dict[str, str]:
    """Set keys; an empty one is removed."""
    async with writing(db):
        keys = {k: v for k, v in {**await search_keys(db), **changes}.items() if v}
        await db.execute(
            "INSERT INTO settings (key, value_json) VALUES (?, ?)"
            " ON CONFLICT (key) DO UPDATE SET value_json = excluded.value_json",
            (SEARCH_KEYS, json.dumps(keys)),
        )
    return keys


async def put(db: aiosqlite.Connection, changes: dict[str, Any]) -> dict[str, Any]:
    async with writing(db):
        for key, value in changes.items():
            if key in DEFAULTS:
                await db.execute(
                    "INSERT INTO settings (key, value_json) VALUES (?, ?)"
                    " ON CONFLICT (key) DO UPDATE SET value_json = excluded.value_json",
                    (key, json.dumps(value, ensure_ascii=False)),
                )
    return await get_all(db)
