"""The browser pane's connection: `WS /api/chats/{id}/browser`, and the browser's data.

To the pane: the page as JPEG pictures (binary), and JSON: `state` (address, title, tabs, whether
it loads, a question the page asks), `list` (a select's options, for the pane to draw),
`copied`, `error`. From the pane: what the user does (browser/session.py, `Viewer.handle`).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from typing import Any

from fastapi import APIRouter, Request, Response, WebSocket, WebSocketDisconnect

from ..browser.cdp import CdpError
from ..browser.session import BrowserError, Browsers, DialogOpenError, Viewer, find_browser

router = APIRouter()

REPLACED = 4001  # another window shows this chat's browser now


@router.get("/browser")
async def browser_info(request: Request) -> dict[str, Any]:
    browsers: Browsers = request.app.state.browsers
    return {
        "found": await asyncio.to_thread(find_browser),
        "has_data": browsers.data_dir is not None and browsers.profile.exists(),
    }


@router.delete("/browser/data", status_code=204)
async def clear_browser(request: Request) -> Response:
    """Close the browser and delete its cookies, sign-ins and history."""
    await request.app.state.browsers.clear()
    return Response(status_code=204)


@router.websocket("/chats/{chat_id}/browser")
async def browser_pane(ws: WebSocket, chat_id: str) -> None:
    found = await ws.app.state.chats.find(chat_id)
    await ws.accept()
    if found is None:
        await ws.close(4004)
        return
    chat = ws.app.state.browsers.of(chat_id, private=found[1].temporary)

    async def send(message: dict[str, Any] | bytes) -> None:
        if isinstance(message, bytes):
            await ws.send_bytes(message)
        else:
            await ws.send_text(json.dumps(message))

    viewer = Viewer(chat, send)
    pump = asyncio.create_task(viewer.pump())
    try:
        # The pane says how big it is first, so the page is laid out once.
        await viewer.handle(await ws.receive_text())
        if chat.viewer is not None:
            chat.viewer.reply({"type": "replaced"})
        chat.viewer = viewer
        try:
            tab = await chat.ready()
            await viewer.follow(None, tab)
        except (BrowserError, CdpError) as exc:
            viewer.reply({"type": "error", "message": str(exc)})
        while True:
            raw = await ws.receive_text()
            try:
                await viewer.handle(raw)
            except DialogOpenError:
                pass  # the state shows it
            except (BrowserError, CdpError) as exc:
                viewer.reply({"type": "error", "message": str(exc)})
            except (KeyError, TypeError, ValueError):
                pass
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        pump.cancel()
        if chat.viewer is viewer:
            chat.viewer = None
            if chat.tab is not None:
                with contextlib.suppress(CdpError, BrowserError):
                    await chat.send(chat.tab, "Page.stopScreencast")
