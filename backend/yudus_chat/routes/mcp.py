"""`/api/mcp-servers`: MCP servers whose tools the model can use."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field

from .. import mcp_store, settings_store
from ..mcp_store import McpServer
from ..tools.mcp_tools import McpManager

router = APIRouter()

Policy = Literal["auto", "ask", "off"]


class ServerIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    transport: Literal["stdio", "http"]
    command: str | None = None
    args: list[str] = Field(default_factory=list)
    env: dict[str, str] = Field(default_factory=dict)
    url: str | None = None
    headers: dict[str, str] = Field(default_factory=dict)
    enabled: bool = True


class ServerPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=80)
    transport: Literal["stdio", "http"] | None = None
    command: str | None = None
    args: list[str] | None = None
    env: dict[str, str] | None = None
    url: str | None = None
    headers: dict[str, str] | None = None
    enabled: bool | None = None
    # Tool name → policy; merged into the saved policies.
    tool_policy: dict[str, Policy] | None = None


class ImportConfig(BaseModel):
    # `{"mcpServers": {...}}`, or the inner object alone.
    config: dict[str, Any]


def _manager(request: Request) -> McpManager:
    return request.app.state.mcp


async def _enabled(request: Request) -> bool:
    return bool((await settings_store.get_all(request.app.state.db)).get("mcp_enabled"))


def _json(request: Request, s: McpServer) -> dict[str, Any]:
    return {**s.to_json(), **_manager(request).status(s)}


def _check(s: McpServer) -> None:
    if s.transport == "stdio" and not (s.command or "").strip():
        raise HTTPException(422, "A stdio server needs a command")
    if s.transport == "http" and not (s.url or "").startswith(("http://", "https://")):
        raise HTTPException(422, "An HTTP server needs an http(s) URL")


async def _name(request: Request, name: str, except_id: str | None = None) -> str:
    try:
        clean = mcp_store.valid_name(name)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    if await mcp_store.name_taken(request.app.state.db, clean, except_id):
        raise HTTPException(409, f"There is already a server named {clean}")
    return clean


async def sync(request: Request) -> None:
    """Connect or disconnect servers to match the saved settings."""
    servers = await mcp_store.list_all(request.app.state.db)
    await _manager(request).apply(servers, await _enabled(request))


@router.get("/mcp-servers")
async def list_servers(request: Request) -> list[dict[str, Any]]:
    return [_json(request, s) for s in await mcp_store.list_all(request.app.state.db)]


@router.post("/mcp-servers", status_code=201)
async def create_server(request: Request, body: ServerIn) -> dict[str, Any]:
    fields = body.model_dump()
    fields["name"] = await _name(request, body.name)
    probe = McpServer(id="", created_at="", **fields)
    _check(probe)
    s = await mcp_store.create(request.app.state.db, **fields)
    await sync(request)
    return _json(request, s)


@router.post("/mcp-servers/import")
async def import_servers(request: Request, body: ImportConfig) -> dict[str, Any]:
    """Add servers from a pasted `{"mcpServers": {...}}` config. Existing names are skipped."""
    cfg = body.config.get("mcpServers", body.config)
    if not isinstance(cfg, dict) or not cfg:
        raise HTTPException(422, 'No servers found: expected {"mcpServers": {"name": {...}}}')
    db = request.app.state.db
    added: list[dict[str, Any]] = []
    skipped: list[str] = []
    errors: list[str] = []
    for name, entry in cfg.items():
        try:
            fields = mcp_store.from_config(str(name), entry)
        except ValueError as exc:
            errors.append(str(exc))
            continue
        if await mcp_store.name_taken(db, fields["name"]):
            skipped.append(fields["name"])
            continue
        added.append((await mcp_store.create(db, **fields)).to_json())
    if added:
        await sync(request)
    return {"added": added, "skipped": skipped, "errors": errors}


@router.patch("/mcp-servers/{server_id}")
async def update_server(request: Request, server_id: str, body: ServerPatch) -> dict[str, Any]:
    db = request.app.state.db
    s = await mcp_store.get(db, server_id)
    if s is None:
        raise HTTPException(404, "Server not found")
    changes = body.model_dump(exclude_unset=True)
    reconnect = False
    if changes.get("name") is not None:
        # Only the tools' names change with it: the connection stays.
        s.name = await _name(request, changes["name"], server_id)
    for key in ("transport", "command", "args", "url"):
        if changes.get(key) is not None and changes[key] != getattr(s, key):
            setattr(s, key, changes[key])
            reconnect = True
    for key in ("env", "headers"):
        if changes.get(key) is not None:
            value = mcp_store.unmask(changes[key], getattr(s, key))
            reconnect |= value != getattr(s, key)
            setattr(s, key, value)
    if changes.get("tool_policy") is not None:
        s.tool_policy = {**s.tool_policy, **changes["tool_policy"]}
    if changes.get("enabled") is not None:
        s.enabled = changes["enabled"]
    _check(s)
    await mcp_store.save(db, s)
    if reconnect:
        await _manager(request).stop(s.id)
    else:
        _manager(request).update_server(s)
    await sync(request)
    return _json(request, s)


@router.delete("/mcp-servers/{server_id}", status_code=204)
async def delete_server(request: Request, server_id: str) -> Response:
    await _manager(request).stop(server_id)
    await mcp_store.delete(request.app.state.db, server_id)
    return Response(status_code=204)


@router.post("/mcp-servers/{server_id}/restart")
async def restart_server(request: Request, server_id: str) -> dict[str, Any]:
    """Reconnect and list its tools again. Waits for the connection (up to a minute)."""
    s = await mcp_store.get(request.app.state.db, server_id)
    if s is None:
        raise HTTPException(404, "Server not found")
    if not s.enabled or not await _enabled(request):
        raise HTTPException(409, "Turn the server (and MCP servers) on first")
    await _manager(request).restart(s)
    return _json(request, s)
