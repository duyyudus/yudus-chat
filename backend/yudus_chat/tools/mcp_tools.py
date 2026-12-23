"""MCP servers as tool sources, through the official `mcp` SDK.

Each enabled server is connected once and kept connected, in a task of its own (the SDK's
context managers must be entered and left in the same task). Its tools go into the registry as
`server__tool`, with the server's description and JSON schema, and are called through the
open session. Only tools are supported: no resources, prompts or sampling.

Each tool's policy comes from the server's settings: 'ask' (the default) pauses the call until
the user approves it, 'auto' runs it, 'off' leaves it out.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
import tempfile
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from typing import Any

from ..chat_files import IMAGE_TYPES
from ..mcp_store import McpServer
from .registry import Registry, Tool, ToolContext, ToolResult
from .run_python import MAX_IMAGE_BYTES, MAX_IMAGES

log = logging.getLogger(__name__)

CONNECT_TIMEOUT = 60.0  # seconds; `npx` may download the server on first start
# Only for servers that hang: a call may well take minutes, and the user can stop it.
CALL_TIMEOUT = 1800.0
STOP_TIMEOUT = 5.0
MAX_NAME = 64  # OpenAI's limit on function names


def tool_name(server: str, tool: str) -> str:
    name = re.sub(r"[^A-Za-z0-9_-]", "_", f"{server}__{tool}")
    return name[:MAX_NAME]


def _error_text(exc: BaseException) -> str:
    """The first real error inside anyio's exception groups."""
    while isinstance(exc, BaseExceptionGroup) and exc.exceptions:
        exc = exc.exceptions[0]
    text = str(exc).strip() or type(exc).__name__
    if isinstance(exc, FileNotFoundError):
        text = f"Command not found: {exc.filename or text}"
    return text


def _maybe_done(exc: BaseException) -> bool:
    """Whether the server may have done what a failed call asked. Not if it answered that it
    won't; but if the connection broke, or it took too long, only the answer may be missing."""
    from mcp.shared.exceptions import MCPError
    from mcp_types import CONNECTION_CLOSED, INTERNAL_ERROR, PARSE_ERROR, REQUEST_TIMEOUT

    lost = {CONNECTION_CLOSED, INTERNAL_ERROR, PARSE_ERROR, REQUEST_TIMEOUT}
    return not isinstance(exc, MCPError) or exc.error.code in lost


def convert_result(result: Any) -> ToolResult:
    """A CallToolResult as the model's text plus what the tool card shows."""
    texts: list[str] = []
    images: list[dict[str, str]] = []

    def add_image(mime_type: str, data: str) -> None:
        if len(images) >= MAX_IMAGES or len(data) * 3 // 4 > MAX_IMAGE_BYTES:
            texts.append(
                f"[image: {mime_type}, not shown to the user: at most {MAX_IMAGES} images of "
                f"{MAX_IMAGE_BYTES // 1_000_000} MB each]"
            )
            return
        texts.append(f"[image: {mime_type}]")
        images.append({"mime_type": mime_type, "data": data})

    for c in result.content or []:
        kind = getattr(c, "type", "")
        if kind == "text":
            texts.append(c.text)
        elif kind == "image":
            add_image(c.mime_type, c.data)
        elif kind == "audio":
            texts.append(f"[audio: {c.mime_type}]")
        elif kind == "resource_link":
            texts.append(f"[resource: {c.name} — {c.uri}]")
        elif kind == "resource":
            r = c.resource
            blob = getattr(r, "blob", None)
            if blob and r.mime_type in IMAGE_TYPES.values():
                add_image(r.mime_type, blob)
            else:
                texts.append(getattr(r, "text", None) or f"[resource: {r.uri}]")
    if not texts and result.structured_content is not None:
        texts.append(json.dumps(result.structured_content, ensure_ascii=False, indent=2))
    text = "\n\n".join(t for t in texts if t) or "(the tool returned nothing)"
    ok = not result.is_error
    first = next((ln.strip() for ln in text.splitlines() if ln.strip()), "")
    summary = (first[:80] + ("…" if len(first) > 80 else "")) if ok else f"Error: {first[:80]}"
    meta: dict[str, Any] = {"preview": text[:4000]}
    if images:
        meta["images"] = images
    return ToolResult(text if ok else f"Error: {text}", summary=summary, meta=meta, ok=ok)


@dataclass(slots=True)
class Conn:
    server: McpServer
    status: str = "connecting"  # connecting | connected | error | stopped
    error: str | None = None
    tools: list[dict[str, Any]] = field(default_factory=list)
    client: Any = None
    task: asyncio.Task[None] | None = None
    stop: asyncio.Event = field(default_factory=asyncio.Event)
    ready: asyncio.Event = field(default_factory=asyncio.Event)
    # The server name its tools were registered under (it can be renamed).
    registered_as: str | None = None


class McpManager:
    def __init__(self, registry: Registry) -> None:
        self.registry = registry
        self.conns: dict[str, Conn] = {}
        self._watchers: set[asyncio.Task[None]] = set()

    # --- state ---------------------------------------------------------------------

    def status(self, server: McpServer) -> dict[str, Any]:
        conn = self.conns.get(server.id)
        if conn is None:
            state = "disabled" if not server.enabled else "stopped"
            return {"status": state, "error": None, "tools": []}
        return {
            "status": conn.status,
            "error": conn.error,
            "tools": [
                {**t, "policy": server.policy(t["name"]), "id": tool_name(server.name, t["name"])}
                for t in conn.tools
            ],
        }

    def _register(self, conn: Conn) -> None:
        if conn.registered_as:
            self.registry.remove_server(conn.registered_as)
            conn.registered_as = None
        if conn.status != "connected":
            return
        s = conn.server
        for t in conn.tools:
            policy = s.policy(t["name"])
            if policy == "off":
                continue
            self.registry.add(self._tool(conn, t, needs_approval=policy == "ask"))
        conn.registered_as = s.name

    def _tool(self, conn: Conn, t: dict[str, Any], needs_approval: bool) -> Tool:
        remote = t["name"]

        async def run(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
            client = conn.client
            if client is None or conn.status != "connected":
                return ToolResult(
                    f"Error: the MCP server '{conn.server.name}' is not connected.",
                    summary="Server not connected",
                    ok=False,
                )
            try:
                result = await client.call_tool(remote, args, read_timeout_seconds=CALL_TIMEOUT)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                msg = _error_text(exc)
                return ToolResult(
                    f"Error: {msg.rstrip('.')}.",
                    summary=msg[:200],
                    ok=False,
                    uncertain=_maybe_done(exc),
                )
            return convert_result(result)

        schema = dict(t.get("input_schema") or {})
        schema.setdefault("type", "object")
        schema.setdefault("properties", {})
        desc = (t.get("description") or t.get("title") or remote).strip()
        return Tool(
            name=tool_name(conn.server.name, remote),
            title=t.get("title") or remote,
            description=desc[:1024],
            parameters=schema,
            run=run,
            changes=True,
            timeout=CALL_TIMEOUT + 5,
            needs_approval=needs_approval,
            server=conn.server.name,
        )

    def update_server(self, server: McpServer) -> None:
        """New settings (tool policies, name) for a server whose connection can stay."""
        conn = self.conns.get(server.id)
        if conn is not None:
            conn.server = server
            self._register(conn)

    # --- connecting ----------------------------------------------------------------

    async def apply(self, servers: list[McpServer], enabled: bool) -> None:
        """Connect the servers that should be, disconnect the rest."""
        wanted = {s.id: s for s in servers if enabled and s.enabled}
        for sid in list(self.conns):
            if sid not in wanted:
                await self.stop(sid)
        for s in wanted.values():
            if s.id not in self.conns:
                self.start(s)

    def start(self, server: McpServer) -> Conn:
        conn = Conn(server)
        self.conns[server.id] = conn
        conn.task = asyncio.create_task(self._run(conn), name=f"mcp:{server.name}")
        self._watchers.add(task := asyncio.create_task(self._watchdog(conn)))
        task.add_done_callback(self._watchers.discard)
        return conn

    async def restart(self, server: McpServer, wait: float = CONNECT_TIMEOUT) -> None:
        await self.stop(server.id)
        conn = self.start(server)
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(conn.ready.wait(), wait)

    async def stop(self, server_id: str) -> None:
        conn = self.conns.pop(server_id, None)
        if conn is None:
            return
        conn.stop.set()
        if conn.task is not None:
            done, _ = await asyncio.wait({conn.task}, timeout=STOP_TIMEOUT)
            if not done:
                conn.task.cancel()
                with contextlib.suppress(Exception):
                    await asyncio.wait({conn.task}, timeout=STOP_TIMEOUT)
        if conn.registered_as:
            self.registry.remove_server(conn.registered_as)

    async def close(self) -> None:
        for sid in list(self.conns):
            await self.stop(sid)

    async def _watchdog(self, conn: Conn) -> None:
        try:
            await asyncio.wait_for(conn.ready.wait(), CONNECT_TIMEOUT)
        except TimeoutError:
            if conn.status == "connecting" and conn.task is not None:
                conn.task.cancel()
                conn.status = "error"
                conn.error = f"No answer after {CONNECT_TIMEOUT:.0f} seconds"
                conn.ready.set()

    def _transport(self, s: McpServer, stack: AsyncExitStack, errlog: Any) -> Any:
        if s.transport == "http":
            import httpx2
            from mcp.client.streamable_http import streamable_http_client
            from mcp.shared._httpx_utils import create_mcp_http_client

            http = create_mcp_http_client(
                headers=s.headers or None,
                # The SDK's own read limit (5 min) would end a long call.
                timeout=httpx2.Timeout(30.0, read=CALL_TIMEOUT),
            )
            stack.push_async_callback(http.aclose)
            return streamable_http_client(s.url or "", http_client=http)
        from mcp.client.stdio import StdioServerParameters, stdio_client

        params = StdioServerParameters(command=s.command or "", args=s.args, env=s.env or None)
        return stdio_client(params, errlog=errlog)

    async def _run(self, conn: Conn) -> None:
        from mcp import Client

        s = conn.server
        # The server's stderr, for the error shown when it fails to start.
        errlog = tempfile.TemporaryFile(mode="w+", encoding="utf-8", errors="replace")  # noqa: SIM115
        try:
            async with AsyncExitStack() as stack:
                client = Client(self._transport(s, stack, errlog))
                await stack.enter_async_context(client)
                tools: list[dict[str, Any]] = []
                cursor = None
                for _ in range(50):
                    page = await client.list_tools(cursor=cursor)
                    tools += [
                        {
                            "name": t.name,
                            "title": t.title,
                            "description": t.description or "",
                            "input_schema": t.input_schema,
                        }
                        for t in page.tools
                    ]
                    cursor = page.next_cursor
                    if not cursor:
                        break
                conn.client, conn.tools, conn.status, conn.error = client, tools, "connected", None
                self._register(conn)
                conn.ready.set()
                log.info("MCP server %s connected (%d tools)", s.name, len(tools))
                await conn.stop.wait()
            conn.status = "stopped"
        except asyncio.CancelledError:
            if conn.status != "error":
                conn.status = "stopped"
            raise
        except BaseException as exc:
            conn.status = "error"
            conn.error = _error_text(exc)
            with contextlib.suppress(Exception):
                errlog.seek(0)
                tail = errlog.read()[-1500:].strip()
                if tail:
                    conn.error += f"\n\n{tail}"
            log.warning("MCP server %s failed: %s", s.name, conn.error)
        finally:
            conn.client = None
            if conn.registered_as and self.conns.get(s.id) is conn:
                self.registry.remove_server(conn.registered_as)
                conn.registered_as = None
            conn.ready.set()
            errlog.close()
