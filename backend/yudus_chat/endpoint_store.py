"""The `endpoints` table: OpenAI-compatible servers the user has added."""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime

import aiosqlite

from .db import reading, writing

KINDS = ("auto", "llamacpp", "lmstudio", "ollama", "vllm", "tabbyapi", "generic")


@dataclass(slots=True)
class Endpoint:
    id: str
    # "" = automatic: shown as the server software and address (see routes/endpoints).
    name: str
    base_url: str
    api_key: str | None
    enabled: bool
    kind: str
    sort: int
    created_at: str
    # The models to offer, by name, for servers that list very many. Empty = all of them.
    models: list[str] = field(default_factory=list)

    def public(self) -> dict[str, object]:
        """What the frontend may see: never the key itself, only whether one is set."""
        return {
            "id": self.id,
            "name": self.name,
            "base_url": self.base_url,
            "has_api_key": bool(self.api_key),
            "enabled": self.enabled,
            "kind": self.kind,
            "sort": self.sort,
            "created_at": self.created_at,
            "models": self.models,
        }


def _row(row: aiosqlite.Row) -> Endpoint:
    return Endpoint(
        id=row["id"],
        name=row["name"],
        base_url=row["base_url"],
        api_key=row["api_key"],
        enabled=bool(row["enabled"]),
        kind=row["kind"],
        sort=row["sort"],
        created_at=row["created_at"],
        models=json.loads(row["models_json"]),
    )


async def list_all(db: aiosqlite.Connection) -> list[Endpoint]:
    async with reading(db), db.execute("SELECT * FROM endpoints ORDER BY sort, created_at") as cur:
        return [_row(r) for r in await cur.fetchall()]


async def get(db: aiosqlite.Connection, endpoint_id: str) -> Endpoint | None:
    async with (
        reading(db),
        db.execute("SELECT * FROM endpoints WHERE id = ?", (endpoint_id,)) as cur,
    ):
        row = await cur.fetchone()
    return _row(row) if row else None


async def create(
    db: aiosqlite.Connection,
    *,
    name: str,
    base_url: str,
    api_key: str | None = None,
    enabled: bool = True,
    kind: str = "auto",
    models: list[str] | None = None,
) -> Endpoint:
    async with writing(db):
        async with (
            reading(db),
            db.execute("SELECT COALESCE(MAX(sort), -1) + 1 FROM endpoints") as cur,
        ):
            row = await cur.fetchone()
        ep = Endpoint(
            id=uuid.uuid4().hex,
            name=name,
            base_url=base_url,
            api_key=api_key or None,
            enabled=enabled,
            kind=kind,
            sort=row[0] if row else 0,
            created_at=datetime.now(UTC).isoformat(),
            models=models or [],
        )
        await db.execute(
            "INSERT INTO endpoints (id, name, base_url, api_key, enabled, kind, sort, created_at,"
            " models_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                ep.id,
                ep.name,
                ep.base_url,
                ep.api_key,
                int(ep.enabled),
                ep.kind,
                ep.sort,
                ep.created_at,
                json.dumps(ep.models),
            ),
        )
    return ep


_UPDATABLE = ("name", "base_url", "api_key", "enabled", "kind", "sort", "models_json")


async def update(db: aiosqlite.Connection, endpoint_id: str, **fields: object) -> Endpoint | None:
    if "models" in fields:
        fields["models_json"] = json.dumps(fields["models"])
    changes = {k: v for k, v in fields.items() if k in _UPDATABLE}
    if "api_key" in changes:
        changes["api_key"] = changes["api_key"] or None
    if "enabled" in changes:
        changes["enabled"] = int(bool(changes["enabled"]))
    if changes:
        sets = ", ".join(f"{k} = ?" for k in changes)
        async with writing(db):
            await db.execute(
                f"UPDATE endpoints SET {sets} WHERE id = ?", (*changes.values(), endpoint_id)
            )
    return await get(db, endpoint_id)


async def delete(db: aiosqlite.Connection, endpoint_id: str) -> bool:
    async with writing(db):
        cur = await db.execute("DELETE FROM endpoints WHERE id = ?", (endpoint_id,))
    return cur.rowcount > 0
