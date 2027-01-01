"""`/api/tools`: the tools the model can be given, and whether each is available."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from .. import settings_store, side
from ..chat_store import AUTO_TOOLS
from ..tools import run_command, run_python

router = APIRouter()


class EnvSetup(BaseModel):
    # Space-separated package specs, e.g. "numpy pandas sympy". Saved as the setting too.
    packages: str = Field(default="", max_length=2000)
    # Delete the venv first, along with anything else installed in it.
    reset: bool = False


@router.get("/tools")
async def list_tools(request: Request) -> list[dict[str, Any]]:
    """Every tool, built-in and from MCP servers, with its availability and approval."""
    settings = await settings_store.get_all(request.app.state.db)
    registry = request.app.state.tools
    return [
        {
            **t.info(),
            "available": registry.available(t, settings),
            "needs_approval": registry.needs_approval(t, settings),
            "auto": t.name in AUTO_TOOLS,  # in a new chat
            "in_side": not side.refuses(t),
        }
        for t in registry.all()
    ]


@router.get("/tools/run_command/shells")
async def command_shells() -> dict[str, Any]:
    """The OS, and the shell each choice of run_command's runs (Git Bash: None if missing)."""
    return await asyncio.to_thread(run_command.shells)


@router.get("/tools/run_python/env")
async def python_env(request: Request) -> dict[str, Any]:
    return await run_python.env_status(request.app.state.data_dir)


@router.post("/tools/run_python/env")
async def setup_python_env(request: Request, body: EnvSetup) -> dict[str, Any]:
    """Create run_python's venv if needed and install packages into it."""
    data_dir = request.app.state.data_dir
    if data_dir is None:
        raise HTTPException(409, "No data directory")
    db = request.app.state.db
    current = (await settings_store.get_all(db)).get("run_python") or {}
    await settings_store.put(db, {"run_python": {**current, "packages": body.packages.strip()}})
    result = await run_python.setup_env(data_dir, body.packages, body.reset)
    return {**result, **await run_python.env_status(data_dir)}
