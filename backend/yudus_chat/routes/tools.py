"""`/api/tools`: the tools the model can be given, and whether each is available."""

from __future__ import annotations

import asyncio
import contextlib
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from .. import settings_store, skills
from ..tools import run_command, run_python
from ..work_dir import FolderError, check_folder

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
        }
        for t in registry.all()
    ]


@router.get("/skills")
async def list_skills(request: Request) -> dict[str, Any]:
    """The app's skills folder (made if missing), its skills with whether each is on, and the
    folders in it that couldn't be used. The skills of a chat's folder aren't listed here."""
    data_dir = request.app.state.data_dir
    if data_dir is None:
        raise HTTPException(409, "No data directory")
    off = skills.off_of(await settings_store.get_all(request.app.state.db))
    folder, found, problems = await asyncio.to_thread(skills.app_skills, data_dir)
    return {
        "folder": str(folder),
        "skills": [{**s.to_json(), "on": s.name not in off} for s in found],
        "problems": [{"folder": str(p.folder), "message": p.message} for p in problems],
    }


@router.get("/skills/available")
async def available_skills(request: Request, work_dir: str = "") -> list[dict[str, Any]]:
    """The skills a chat could use, for its settings: the app's, and the folder's when it works
    in `work_dir`. `on` is what Settings says; the chat's own switches aren't counted."""
    data_dir = request.app.state.data_dir
    folder = None
    if work_dir:
        # A folder that's gone or not allowed only costs the chat that folder's skills.
        with contextlib.suppress(FolderError):
            folder = Path(await asyncio.to_thread(check_folder, work_dir, data_dir))
    off = skills.off_of(await settings_store.get_all(request.app.state.db))
    found = await asyncio.to_thread(skills.find, data_dir, folder)
    return [{**s.to_json(), "on": s.name not in off} for s in found]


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
