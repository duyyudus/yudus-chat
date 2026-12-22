"""A small client for the Chrome DevTools protocol: commands and events over one WebSocket.

Every page is a session on the same connection ("flattened" sessions).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import Callable
from typing import Any

import websockets

Handler = Callable[[str, dict[str, Any], str | None], None]


class CdpError(Exception):
    """The browser refused a command, or is gone."""


class Cdp:
    def __init__(self, ws: websockets.ClientConnection, on_event: Handler) -> None:
        self._ws = ws
        self._on_event = on_event
        self._waiting: dict[int, asyncio.Future[dict[str, Any]]] = {}
        self._next = 0
        self.closed = asyncio.Event()
        self._reader = asyncio.create_task(self._read())

    @classmethod
    async def connect(cls, url: str, on_event: Handler) -> Cdp:
        # Pictures of pages come through here, so no size limit. It is this computer's browser.
        ws = await websockets.connect(url, max_size=None, ping_interval=None, proxy=None)
        return cls(ws, on_event)

    async def send(
        self, method: str, session: str | None = None, *, limit: float = 30, **params: Any
    ) -> dict[str, Any]:
        if self.closed.is_set():
            raise CdpError("The browser was closed")
        self._next += 1
        number = self._next
        message: dict[str, Any] = {"id": number, "method": method, "params": params}
        if session:
            message["sessionId"] = session
        future: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self._waiting[number] = future
        try:
            await self._ws.send(json.dumps(message))
            return await asyncio.wait_for(future, limit)
        except TimeoutError:
            raise CdpError(f"The browser didn't answer in {limit:g} seconds") from None
        except websockets.ConnectionClosed:
            raise CdpError("The browser was closed") from None
        finally:
            self._waiting.pop(number, None)

    async def _read(self) -> None:
        try:
            async for raw in self._ws:
                message = json.loads(raw)
                if "id" in message:
                    future = self._waiting.get(message["id"])
                    if future is None or future.done():
                        continue
                    if "error" in message:
                        future.set_exception(CdpError(message["error"].get("message", "Failed")))
                    else:
                        future.set_result(message.get("result") or {})
                elif "method" in message:
                    with contextlib.suppress(Exception):
                        self._on_event(
                            message["method"], message.get("params") or {}, message.get("sessionId")
                        )
        except websockets.ConnectionClosed:
            pass
        finally:
            self.closed.set()
            for future in self._waiting.values():
                if not future.done():
                    future.set_exception(CdpError("The browser was closed"))

    async def close(self) -> None:
        with contextlib.suppress(Exception):
            await self._ws.close()
        self._reader.cancel()
