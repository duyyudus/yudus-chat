"""`/api/endpoints` and `/api/models`."""

from __future__ import annotations

import asyncio
import time
from dataclasses import replace
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, HTTPException, Query, Request, Response
from pydantic import AfterValidator, BaseModel, Field, StringConstraints

from .. import endpoint_store as store
from .. import model_store
from ..endpoint_store import Endpoint
from ..llm.discovery import (
    SERVER_NAMES,
    Discovery,
    ModelInfo,
    api_base,
    discover,
    scan_localhost,
)

router = APIRouter()

MODELS_TTL = 60.0


def _check_url(v: str) -> str:
    v = v.strip()
    parts = urlsplit(v)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise ValueError("Base URL must start with http:// or https://")
    return v.rstrip("/")


BaseUrl = Annotated[str, AfterValidator(_check_url)]
Name = Annotated[str, StringConstraints(strip_whitespace=True, max_length=100)]
ModelName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]
# Without repeats, in the order given.
ModelNames = Annotated[
    list[ModelName], Field(max_length=1000), AfterValidator(lambda v: list(dict.fromkeys(v)))
]
Kind = Literal["auto", "llamacpp", "lmstudio", "ollama", "vllm", "tabbyapi", "generic"]


class EndpointCreate(BaseModel):
    # Empty: named after the server software and address.
    name: Name = ""
    base_url: BaseUrl
    api_key: str | None = None
    enabled: bool = True
    kind: Kind = "auto"
    # The only models to offer; empty: all of them.
    models: ModelNames = []


class EndpointPatch(BaseModel):
    name: Name | None = None
    base_url: BaseUrl | None = None
    # Omit to keep the saved key; "" or null clears it.
    api_key: str | None = None
    enabled: bool | None = None
    kind: Kind | None = None
    sort: int | None = None
    models: ModelNames | None = None


class ModelsQuery(BaseModel):
    base_url: BaseUrl
    api_key: str | None = None


class ModelCache:
    """Discovery results per endpoint, kept for MODELS_TTL seconds.

    Also remembers which server software answered, so the next discovery asks it first.
    """

    def __init__(self) -> None:
        self._entries: dict[str, tuple[float, tuple[str, str | None, str], Discovery]] = {}
        self._kinds: dict[str, str] = {}

    async def get(
        self, http: httpx.AsyncClient, ep: Endpoint, refresh: bool, *, stale_ok: bool = False
    ) -> Discovery:
        """`stale_ok`: any earlier result for this endpoint will do, however old."""
        key = (ep.base_url, ep.api_key, ep.kind)
        hit = self._entries.get(ep.id)
        fresh = hit is not None and (stale_ok or time.monotonic() - hit[0] < MODELS_TTL)
        if not refresh and hit and hit[1] == key and fresh:
            return hit[2]
        result = await discover(http, ep, self._kinds.get(ep.id))
        if result.kind:
            self._kinds[ep.id] = result.kind
        self._entries[ep.id] = (time.monotonic(), key, result)
        return result

    def kind(self, ep: Endpoint) -> str | None:
        """The server software: as set by the user, else as last detected."""
        return ep.kind if ep.kind != "auto" else self._kinds.get(ep.id)

    def drop(self, endpoint_id: str) -> None:
        self._entries.pop(endpoint_id, None)
        self._kinds.pop(endpoint_id, None)


def offered(ep: Endpoint, models: list[ModelInfo]) -> list[ModelInfo]:
    """The endpoint's models, all but its chosen ones hidden. Those the server doesn't list come
    last. Hidden ones stay: chats may use them, and an override can show them."""
    if not ep.models:
        return models
    return [replace(m, hidden=m.id not in ep.models) for m in models] + [
        ModelInfo(id=name) for name in unlisted(ep, models)
    ]


def unlisted(ep: Endpoint, models: list[ModelInfo]) -> list[str]:
    """The endpoint's chosen models that the server doesn't list."""
    listed = {m.id for m in models}
    return [name for name in ep.models if name not in listed]


async def _show(request: Request, endpoint_id: str, names: list[str]) -> None:
    """Choosing a model for the endpoint undoes having hidden it."""
    db = request.app.state.db
    for name in names:
        o = await model_store.get(db, endpoint_id, name)
        if o is not None and o.hidden:
            o.hidden = None
            await model_store.put(db, o)


async def model_info(request: Request, ep: Endpoint, model_id: str) -> dict[str, Any] | None:
    """One model as the app uses it (detected + override), for building a request."""
    d = await request.app.state.models.get(request.app.state.http, ep, False, stale_ok=True)
    o = await model_store.get(request.app.state.db, ep.id, model_id)
    m = next((m for m in offered(ep, d.models) if m.id == model_id), None)
    if m is None:
        if o is None:
            return None
        m = ModelInfo(id=model_id)
    # The server software decides which optional request fields are sent.
    kind = d.kind or (ep.kind if ep.kind != "auto" else None)
    return {**model_store.merged(m, o), "kind": kind}


def auto_name(base_url: str, kind: str | None) -> str:
    """ "TabbyAPI · 192.168.1.5:8001", or only the address while the software isn't known."""
    host = urlsplit(base_url).netloc.rpartition("@")[2]
    server = SERVER_NAMES.get(kind or "")
    return f"{server} · {host}" if server else host


def _public(request: Request, ep: Endpoint) -> dict[str, Any]:
    name = ep.name or auto_name(ep.base_url, request.app.state.models.kind(ep))
    return {**ep.public(), "name": name, "auto_name": not ep.name}


async def _get_or_404(request: Request, endpoint_id: str) -> Endpoint:
    ep = await store.get(request.app.state.db, endpoint_id)
    if ep is None:
        raise HTTPException(404, "Endpoint not found")
    return ep


@router.get("/endpoints")
async def list_endpoints(request: Request) -> list[dict[str, Any]]:
    return [_public(request, ep) for ep in await store.list_all(request.app.state.db)]


@router.post("/endpoints", status_code=201)
async def create_endpoint(request: Request, body: EndpointCreate) -> dict[str, Any]:
    ep = await store.create(request.app.state.db, **body.model_dump())
    return _public(request, ep)


@router.patch("/endpoints/{endpoint_id}")
async def update_endpoint(
    request: Request, endpoint_id: str, body: EndpointPatch
) -> dict[str, Any]:
    before = await _get_or_404(request, endpoint_id)
    fields = body.model_dump(exclude_unset=True)
    for k in ("name", "base_url", "enabled", "kind", "sort", "models"):
        if k in fields and fields[k] is None:
            del fields[k]
    ep = await store.update(request.app.state.db, endpoint_id, **fields)
    if fields.keys() - {"models"}:  # which ones are offered doesn't change what was detected
        request.app.state.models.drop(endpoint_id)
    assert ep is not None
    await _show(request, ep.id, [name for name in ep.models if name not in before.models])
    return _public(request, ep)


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


@router.post("/endpoints/models")
async def models_at(request: Request, body: ModelsQuery) -> dict[str, Any]:
    """The models a server lists, before it is added as an endpoint."""
    # "generic": only /models is asked, nothing about each model.
    ep = Endpoint("", "", body.base_url, body.api_key or None, True, "generic", 0, "")
    return (await discover(request.app.state.http, ep)).to_json()


@router.post("/endpoints/scan")
async def scan_endpoints(request: Request) -> dict[str, Any]:
    """Probe localhost's usual ports. Servers already added are marked `added`."""
    found = await scan_localhost(request.app.state.http)
    existing = {api_base(ep.base_url) for ep in await store.list_all(request.app.state.db)}
    for f in found:
        f["added"] = f["base_url"] in existing or any(
            _same_server(f["base_url"], e) for e in existing
        )
    return {"found": found}


def _same_server(a: str, b: str) -> bool:
    """127.0.0.1 and localhost are the same server."""
    pa, pb = urlsplit(a), urlsplit(b)
    local = {"127.0.0.1", "localhost", "::1", "[::1]"}
    return (
        pa.port == pb.port
        and pa.path.rstrip("/") == pb.path.rstrip("/")
        and (pa.hostname in local and pb.hostname in local)
    )


@router.get("/models")
async def list_models(
    request: Request, refresh: Annotated[bool, Query()] = False
) -> list[dict[str, Any]]:
    """Every endpoint with its status and models, in sidebar order. Disabled ones aren't probed.

    Each model is what was detected with the user's override on top; `detected` and
    `override` show the two apart. Models only known from an override (the server doesn't
    list them right now) are left out, but not those chosen for the endpoint.
    """
    endpoints = await store.list_all(request.app.state.db)
    cache: ModelCache = request.app.state.models
    overrides = await model_store.list_all(request.app.state.db)

    async def one(ep: Endpoint) -> dict[str, Any]:
        if not ep.enabled:
            return {"endpoint": _public(request, ep), "status": "disabled", "models": []}
        d = await cache.get(request.app.state.http, ep, refresh)
        data = d.to_json()
        data["models"] = [
            model_store.merged(m, overrides.get((ep.id, m.id)))
            for m in (offered(ep, d.models) if d.ok else [])
        ]
        # Chosen, but not in the server's list: a typing mistake, perhaps.
        data["unlisted"] = unlisted(ep, d.models)
        status = "online" if d.ok else "offline"
        return {"endpoint": _public(request, ep), "status": status, **data}

    return list(await asyncio.gather(*(one(ep) for ep in endpoints)))


MAX_INSTRUCTIONS = 20_000


class CapsIn(BaseModel):
    tools: bool | None = None
    vision: bool | None = None
    reasoning: bool | None = None


class OverrideIn(BaseModel):
    """Every field null (or missing) means "as detected"; all of them unset removes it."""

    hidden: bool | None = None
    context_len: int | None = Field(default=None, ge=256, le=100_000_000)
    caps: CapsIn | None = None
    # Sampling keys as in chat params, plus `extra_body` (object merged into the request)
    # `text_tool_calls` (read `<tool_call>` text for this model) and `instructions` (text
    # added to the system prompt of every chat with this model).
    params: dict[str, Any] | None = None


@router.put("/models/{endpoint_id}/{model_id:path}")
async def put_model_override(
    request: Request, endpoint_id: str, model_id: str, body: OverrideIn
) -> dict[str, Any]:
    await _get_or_404(request, endpoint_id)
    params = dict(body.params or {})
    if (
        "extra_body" in params
        and params["extra_body"] is not None
        and not isinstance(params["extra_body"], dict)
    ):
        raise HTTPException(422, "extra_body must be a JSON object")
    instructions = params.get("instructions")
    if instructions is not None and not isinstance(instructions, str):
        raise HTTPException(422, "instructions must be text")
    if isinstance(instructions, str):
        if len(instructions) > MAX_INSTRUCTIONS:
            raise HTTPException(422, f"instructions can be at most {MAX_INSTRUCTIONS} characters")
        params["instructions"] = instructions.strip() or None
    o = model_store.Override(
        endpoint_id=endpoint_id,
        model_id=model_id,
        hidden=body.hidden,
        context_len=body.context_len,
        caps=body.caps.model_dump(exclude_none=True) if body.caps else {},
        params=params,
    )
    saved = await model_store.put(request.app.state.db, o)
    return {
        "endpoint_id": endpoint_id,
        "model_id": model_id,
        "override": saved.to_json() if saved else None,
    }
