"""`/api/skills`: list the skills, and make, edit, install and delete the app's own."""

from __future__ import annotations

import asyncio
import contextlib
import tempfile
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from .. import settings_store, skill_edit, skill_install, skills
from ..skill_edit import SkillError
from ..work_dir import FolderError, check_folder

router = APIRouter()


class SkillIn(BaseModel):
    name: str = Field(max_length=200)
    description: str = Field(max_length=10_000)
    instructions: str = Field(max_length=skills.MAX_SKILL_BYTES)


class SkillEdit(SkillIn):
    # From when it was read, to notice a change to the file since.
    version: str


class LookIn(BaseModel):
    address: str = Field(min_length=1, max_length=2000)


class AddIn(BaseModel):
    paths: list[str] = Field(min_length=1, max_length=skill_install.MAX_FOUND)


def _data_dir(request: Request) -> Path:
    data_dir = request.app.state.data_dir
    if data_dir is None:
        raise HTTPException(409, "No data directory")
    return Path(data_dir)


async def _do(fn: Any, *args: Any) -> Any:
    """Run it in a thread; a SkillError goes out as its message."""
    try:
        return await asyncio.to_thread(fn, *args)
    except SkillError as e:
        raise HTTPException(e.status, str(e)) from None


async def _rename_off(request: Request, old: str, new: str | None) -> None:
    """Keep Settings' list of switched-off skills in step with a skill's name."""
    db = request.app.state.db
    off = set(skills.off_of(await settings_store.get_all(db)))
    if old in off and old != new:
        off.discard(old)
        if new:
            off.add(new)
        await settings_store.put(db, {"skills_off": sorted(off)})


@router.get("/skills")
async def list_skills(request: Request) -> dict[str, Any]:
    """The app's skills folder (made if missing), its skills with whether each is on, and the
    folders in it that couldn't be used. The skills of a chat's folder aren't listed here."""
    data_dir = _data_dir(request)
    off = skills.off_of(await settings_store.get_all(request.app.state.db))
    folder, found, problems = await asyncio.to_thread(skills.app_skills, data_dir)
    return {
        "folder": str(folder),
        "skills": [{**s.to_json(), "dir": d, "on": s.name not in off} for s, d in found],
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


# --- the app's own ---------------------------------------------------------------------


@router.post("/skills/app", status_code=201)
async def create_skill(request: Request, body: SkillIn) -> dict[str, Any]:
    data_dir = _data_dir(request)
    made = await _do(skill_edit.create, data_dir, body.name, body.description, body.instructions)
    return await _do(skill_edit.read, data_dir, made)


@router.get("/skills/app/{folder}")
async def read_skill(request: Request, folder: str) -> dict[str, Any]:
    return await _do(skill_edit.read, _data_dir(request), folder)


@router.put("/skills/app/{folder}")
async def edit_skill(request: Request, folder: str, body: SkillEdit) -> dict[str, Any]:
    data_dir = _data_dir(request)
    before = await _do(skill_edit.read, data_dir, folder)
    now = await _do(
        skill_edit.update,
        data_dir,
        folder,
        body.name,
        body.description,
        body.instructions,
        body.version,
    )
    after = await _do(skill_edit.read, data_dir, now)
    await _rename_off(request, before["name"], after["name"])
    return after


@router.delete("/skills/app/{folder}", status_code=204)
async def delete_skill(request: Request, folder: str) -> None:
    data_dir = _data_dir(request)
    name = next(
        (s.name for s, d in await asyncio.to_thread(skills.app_folders, data_dir) if d == folder),
        None,
    )
    await _do(skill_edit.remove, await _do(skill_edit.folder_of, data_dir, folder))
    if name:
        await _rename_off(request, name, None)


# --- installing ------------------------------------------------------------------------


def _staged(request: Request, install_id: str) -> skill_install.Staged:
    staged = getattr(request.app.state, "skill_install", None)
    if staged is None or staged.id != install_id:
        raise HTTPException(409, "What was downloaded is no longer kept. Look at it again.")
    return staged


def _keep(request: Request, staged: skill_install.Staged) -> dict[str, Any]:
    # Only the latest: it holds the files in memory.
    request.app.state.skill_install = staged
    return skill_install.to_json(staged, _data_dir(request))


@router.post("/skills/install")
async def look_at_address(request: Request, body: LookIn) -> dict[str, Any]:
    """Download a repository or zip and list the skills in it. Adds nothing."""
    _data_dir(request)
    try:
        staged = await skill_install.look(body.address)
    except SkillError as e:
        raise HTTPException(e.status, str(e)) from None
    return _keep(request, staged)


@router.post("/skills/install/zip")
async def look_at_zip(request: Request, name: str = "skill") -> dict[str, Any]:
    """The same for a zip from this computer, sent as the request's body."""
    _data_dir(request)
    with tempfile.TemporaryFile() as file:
        size = 0
        async for chunk in request.stream():
            size += len(chunk)
            if size > skill_install.MAX_ZIP:
                raise HTTPException(413, f"The zip is over {skill_install.MAX_ZIP // 10**6} MB.")
            file.write(chunk)
        file.seek(0)
        source = skill_install.Source("", name.removesuffix(".zip"))
        staged = await _do(skill_install.stage, file, source)
    return _keep(request, staged)


@router.get("/skills/install/{install_id}/file")
async def install_file(request: Request, install_id: str, skill: str, file: str) -> dict[str, Any]:
    """A file of a skill that was looked at, to read before adding it."""
    found = await _do(skill_install.find, _staged(request, install_id), skill)
    if file not in found.files:
        raise HTTPException(404, "There's no such file in it.")
    return skill_install.shown(found.files[file][0])


@router.post("/skills/install/{install_id}")
async def install(request: Request, install_id: str, body: AddIn) -> dict[str, Any]:
    """Add the chosen skills, as they were shown."""
    staged = _staged(request, install_id)
    added = await _do(skill_install.add, _data_dir(request), staged, body.paths)
    request.app.state.skill_install = None
    return {"added": added}


@router.delete("/skills/install/{install_id}", status_code=204)
async def forget_install(request: Request, install_id: str) -> None:
    staged = getattr(request.app.state, "skill_install", None)
    if staged is not None and staged.id == install_id:
        request.app.state.skill_install = None
