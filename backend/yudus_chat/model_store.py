"""The `model_overrides` table: what the user set for a model where detection was wrong or silent.

Every field is optional; unset means "as detected". Caps not reported by the server and not
overridden default to: tools on, vision off, reasoning unknown (the Think control still shows).
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

import aiosqlite

from .db import reading, writing
from .llm.discovery import ModelInfo

CAPS = ("tools", "vision", "reasoning")


@dataclass(slots=True)
class Override:
    endpoint_id: str
    model_id: str
    hidden: bool | None = None
    context_len: int | None = None
    caps: dict[str, bool] = field(default_factory=dict)
    # Sampling keys, `extra_body` (merged into the request), `text_tool_calls`, and
    # `instructions` (added to the system prompt).
    params: dict[str, Any] = field(default_factory=dict)

    def empty(self) -> bool:
        return (
            self.hidden is None and self.context_len is None and not self.caps and not self.params
        )

    def to_json(self) -> dict[str, Any]:
        return {
            "hidden": self.hidden,
            "context_len": self.context_len,
            "caps": self.caps,
            "params": self.params,
        }


def _row(r: aiosqlite.Row) -> Override:
    return Override(
        endpoint_id=r["endpoint_id"],
        model_id=r["model_id"],
        hidden=None if r["hidden"] is None else bool(r["hidden"]),
        context_len=r["context_len"],
        caps=json.loads(r["caps_json"]) if r["caps_json"] else {},
        params=json.loads(r["params_json"]) if r["params_json"] else {},
    )


async def list_all(db: aiosqlite.Connection) -> dict[tuple[str, str], Override]:
    async with reading(db), db.execute("SELECT * FROM model_overrides") as cur:
        return {(o.endpoint_id, o.model_id): o for o in map(_row, await cur.fetchall())}


async def get(db: aiosqlite.Connection, endpoint_id: str, model_id: str) -> Override | None:
    async with (
        reading(db),
        db.execute(
            "SELECT * FROM model_overrides WHERE endpoint_id = ? AND model_id = ?",
            (endpoint_id, model_id),
        ) as cur,
    ):
        row = await cur.fetchone()
    return _row(row) if row else None


async def put(db: aiosqlite.Connection, o: Override) -> Override | None:
    """Save an override; an empty one is deleted. Returns what is stored."""
    o.caps = {k: v for k, v in o.caps.items() if k in CAPS and isinstance(v, bool)}
    o.params = {k: v for k, v in o.params.items() if v is not None}
    if o.empty():
        async with writing(db):
            await db.execute(
                "DELETE FROM model_overrides WHERE endpoint_id = ? AND model_id = ?",
                (o.endpoint_id, o.model_id),
            )
        return None
    async with writing(db):
        await db.execute(
            "INSERT INTO model_overrides (endpoint_id, model_id, hidden, context_len, caps_json,"
            " params_json) VALUES (?, ?, ?, ?, ?, ?)"
            " ON CONFLICT (endpoint_id, model_id) DO UPDATE SET hidden = excluded.hidden,"
            " context_len = excluded.context_len, caps_json = excluded.caps_json,"
            " params_json = excluded.params_json",
            (
                o.endpoint_id,
                o.model_id,
                None if o.hidden is None else int(o.hidden),
                o.context_len,
                json.dumps(o.caps) if o.caps else None,
                json.dumps(o.params, ensure_ascii=False) if o.params else None,
            ),
        )
    return o


def merged(m: ModelInfo, o: Override | None) -> dict[str, Any]:
    """A model as the app uses it: detected values with the override on top."""
    detected = {
        "context_len": m.context_len,
        "vision": m.vision,
        "tools": m.tools,
        "reasoning": m.reasoning,
        "hidden": m.hidden,
    }
    out: dict[str, Any] = {"id": m.id, **detected, "state": m.state}
    if o is not None:
        if o.hidden is not None:
            out["hidden"] = o.hidden
        if o.context_len is not None:
            out["context_len"] = o.context_len
        for k, v in o.caps.items():
            out[k] = v
    out["detected"] = detected
    out["override"] = o.to_json() if o is not None else None
    return out


def caps_of(model: dict[str, Any] | None) -> dict[str, bool | None]:
    """Capabilities for a request. Unknown tool support counts as on (most models handle it)."""
    model = model or {}
    tools = model.get("tools")
    return {
        "tools": True if tools is None else bool(tools),
        "vision": bool(model.get("vision")),
        "reasoning": model.get("reasoning"),
    }
