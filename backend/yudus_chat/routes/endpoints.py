"""`/api/endpoints` and `/api/models`."""

from __future__ import annotations

import asyncio
import time
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, HTTPException, Query, Request, Response
from pydantic import AfterValidator, BaseModel, Field

from .. import endpoint_store as store
from ..endpoint_store import Endpoint
from ..llm.discovery import Discovery, discover

router = APIRouter()

MODELS_TTL = 60.0


def _check_url(v: str) -> str:
    v = v.strip()
    parts = urlsplit(v)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise ValueError("Base URL must start with http:// or https://")
    return v.rstrip("/")


BaseUrl = Annotated[str, AfterValidator(_check_url)]
Kind = Literal["auto", "llamacpp", "lmstudio", "ollama", "vllm", "generic"]


class EndpointCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    base_url: BaseUrl
    api_key: str | None = None
    enabled: bool = True
    kind: Kind = "auto"


class EndpointPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    base_url: BaseUrl | None = None
    # Omit to keep the saved key; "" or null clears it.
    api_key: str | None = None
    enabled: bool | None = None
    kind: Kind | None = None
    sort: int | None = None


class ModelCache:
    """Discovery results per endpoint, kept for MODELS_TTL seconds."""

    def __init__(self) -> None:
        self._entries: dict[str, tuple[float, tuple[str, str | None], Discovery]] = {}

    async def get(self, http: httpx.AsyncClient, ep: Endpoint, refresh: bool) -> Discovery:
        key = (ep.base_url, ep.api_key)
        hit = self._entries.get(ep.id)
        if not refresh and hit and hit[1] == key and time.monotonic() - hit[0] < MODELS_TTL:
            return hit[2]
        result = await discover(http, ep)
        self._entries[ep.id] = (time.monotonic(), key, result)
        return result

    def drop(self, endpoint_id: str) -> None:
        self._entries.pop(endpoint_id, None)


async def _get_or_404(request: Request, endpoint_id: str) -> Endpoint:
    ep = await store.get(request.app.state.db, endpoint_id)
    if ep is None:
        raise HTTPException(404, "Endpoint not found")
    return ep


@router.get("/endpoints")
async def list_endpoints(request: Request) -> list[dict[str, Any]]:
    return [ep.public() for ep in await store.list_all(request.app.state.db)]


@router.post("/endpoints", status_code=201)
async def create_endpoint(request: Request, body: EndpointCreate) -> dict[str, Any]:
    ep = await store.create(request.app.state.db, **body.model_dump())
    return ep.public()


@router.patch("/endpoints/{endpoint_id}")
async def update_endpoint(
    request: Request, endpoint_id: str, body: EndpointPatch
) -> dict[str, Any]:
    await _get_or_404(request, endpoint_id)
    fields = body.model_dump(exclude_unset=True)
    for k in ("name", "base_url", "enabled", "kind", "sort"):
        if k in fields and fields[k] is None:
            del fields[k]
    ep = await store.update(request.app.state.db, endpoint_id, **fields)
    request.app.state.models.drop(endpoint_id)
    assert ep is not None
    return ep.public()


@router.delete("/endpoints/{endpoint_id}", status_code=204)
async def delete_endpoint(request: Request, endpoint_id: str) -> Response:
    if not await store.delete(request.app.state.db, endpoint_id):
        raise HTTPException(404, "Endpoint not found")
    request.app.state.models.drop(endpoint_id)
    return Response(status_code=204)


@router.post("/endpoints/{endpoint_id}/test")
async def test_endpoint(request: Request, endpoint_id: str) -> dict[str, Any]:
    ep = await _get_or_404(request, endpoint_id)
    result = await request.app.state.models.get(request.app.state.http, ep, refresh=True)
    return result.to_json()


@router.get("/models")
async def list_models(
    request: Request, refresh: Annotated[bool, Query()] = False
) -> list[dict[str, Any]]:
    """Every endpoint with its status and models, in sidebar order. Disabled ones aren't probed."""
    endpoints = await store.list_all(request.app.state.db)
    cache: ModelCache = request.app.state.models

    async def one(ep: Endpoint) -> dict[str, Any]:
        if not ep.enabled:
            return {"endpoint": ep.public(), "status": "disabled", "models": []}
        d = await cache.get(request.app.state.http, ep, refresh)
        return {"endpoint": ep.public(), "status": "online" if d.ok else "offline", **d.to_json()}

    return list(await asyncio.gather(*(one(ep) for ep in endpoints)))
