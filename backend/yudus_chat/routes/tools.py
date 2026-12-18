"""`/api/tools`: the tools the model can be given, and whether each is available."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request

from .. import settings_store

router = APIRouter()


@router.get("/tools")
async def list_tools(request: Request) -> list[dict[str, Any]]:
    settings = await settings_store.get_all(request.app.state.db)
    available = settings.get("tools_enabled") or {}
    return [
        {**t.info(), "available": bool(available.get(t.name, True))}
        for t in request.app.state.tools.all()
    ]
