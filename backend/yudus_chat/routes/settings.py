"""`/api/settings`: app-wide defaults."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from .. import settings_store
from ..tools.search_apis import KEYED
from . import mcp

router = APIRouter()


class SearchSettings(BaseModel):
    max_results: int = Field(default=5, ge=1, le=10)
    region: str = Field(default="wt-wt", pattern=r"^[a-z]{2}-[a-z]{2,3}$")
    safesearch: str = Field(default="moderate", pattern=r"^(on|moderate|off)$")


class PythonSettings(BaseModel):
    timeout: int = Field(default=1800, ge=1, le=86_400)
    packages: str = Field(default="", max_length=2000)


class CommandSettings(BaseModel):
    shell: Literal["auto", "git-bash"] = "auto"
    timeout: int = Field(default=120, ge=1, le=600)
    git_unasked: bool = True


class TimeoutSettings(BaseModel):
    first_token: int = Field(default=600, ge=10, le=3600)
    between_tokens: int = Field(default=180, ge=10, le=1800)


class SettingsPatch(BaseModel):
    system_prompt: str | None = None
    params: dict[str, Any] | None = None
    auto_title: bool | None = None
    confirm_temp_leave: bool | None = None
    tools_enabled: dict[str, bool] | None = None
    max_tool_rounds: int | None = Field(default=None, ge=1, le=50)
    max_folder_rounds: int | None = Field(default=None, ge=1, le=500)
    helpers_at_once: int | None = Field(default=None, ge=1, le=8)
    tool_result_limit: int | None = Field(default=None, ge=1_000, le=200_000)
    search: SearchSettings | None = None
    text_tool_calls: bool | None = None
    tool_approval: dict[str, Literal["ask", "auto"]] | None = None
    run_python: PythonSettings | None = None
    run_command: CommandSettings | None = None
    skills_off: list[str] | None = Field(default=None, max_length=1000)
    timeouts: TimeoutSettings | None = None
    mcp_enabled: bool | None = None


class SearchKeysPatch(BaseModel):
    """Keys to set; "" removes one."""

    exa: str | None = Field(default=None, max_length=500)
    tavily: str | None = Field(default=None, max_length=500)


@router.get("/settings")
async def get_settings(request: Request) -> dict[str, Any]:
    return await settings_store.get_all(request.app.state.db)


@router.put("/settings")
async def put_settings(request: Request, body: SettingsPatch) -> dict[str, Any]:
    changes = {k: v for k, v in body.model_dump(exclude_unset=True).items() if v is not None}
    saved = await settings_store.put(request.app.state.db, changes)
    if "mcp_enabled" in changes:
        await mcp.sync(request)
    return saved


def _which(keys: dict[str, str]) -> dict[str, bool]:
    """What the frontend may see: never a key itself, only whether one is set."""
    return {name: bool(keys.get(name)) for name in KEYED}


@router.get("/settings/search-keys")
async def get_search_keys(request: Request) -> dict[str, bool]:
    return _which(await settings_store.search_keys(request.app.state.db))


@router.put("/settings/search-keys")
async def put_search_keys(request: Request, body: SearchKeysPatch) -> dict[str, bool]:
    changes = {
        k: v.strip() for k, v in body.model_dump(exclude_unset=True).items() if v is not None
    }
    return _which(await settings_store.put_search_keys(request.app.state.db, changes))
