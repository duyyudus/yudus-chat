"""`/api/settings`: app-wide defaults."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from .. import settings_store
from . import mcp

router = APIRouter()


class SearchSettings(BaseModel):
    max_results: int = Field(default=5, ge=1, le=10)
    region: str = Field(default="wt-wt", pattern=r"^[a-z]{2}-[a-z]{2,3}$")
    safesearch: str = Field(default="moderate", pattern=r"^(on|moderate|off)$")


class PythonSettings(BaseModel):
    timeout: int = Field(default=30, ge=1, le=600)
    packages: str = Field(default="", max_length=2000)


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
    tool_result_limit: int | None = Field(default=None, ge=1_000, le=200_000)
    search: SearchSettings | None = None
    text_tool_calls: bool | None = None
    tool_approval: dict[str, Literal["ask", "auto"]] | None = None
    run_python: PythonSettings | None = None
    timeouts: TimeoutSettings | None = None
    mcp_enabled: bool | None = None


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
