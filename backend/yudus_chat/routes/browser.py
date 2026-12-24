"""The browser pane's connection: `WS /api/chats/{id}/browser`, and the browser's data.

To the pane: the page as JPEG pictures (binary), and JSON: `state` (address, title, tabs, whether
it loads, a question the page asks), `list` (a select's options, for the pane to draw),
`copied`, `saved`, `error`. From the pane: what the user does (browser/session.py, `Viewer.handle`).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Request, Response, WebSocket, WebSocketDisconnect

from .. import workspace
from ..browser.cdp import CdpError
from ..browser.session import BrowserError, Browsers, DialogOpenError, Viewer, find_browser
from ..settle import settled
from ..tools.browser import put, untaken
from ..tools.files import FileToolError, Folder
from ..tools.registry import PlanChangedError
from ..work_dir import folder_of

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


async def _file(
    viewer: Viewer, m: dict[str, Any], work_dir: str | None, data: Path | None, chosen: str = ""
) -> None:
    """The user saves a file that the page offered, or doesn't want it. `chosen`: the folder the
    chat works in, "" for its own. It is saved only if that is the one the user saw (`folder`).
    That can take long: while something runs in the folder, nothing else is put there, as it would
    seem to come from the run."""
    chat = viewer.chat
    d = next((d for d in chat.downloads if d.id == m["id"]), None)
    if d is None:
        return
    if d.taken:
        raise BrowserError(f"{d.name} is being saved right now")
    if m["type"] == "save_file":
        if not d.ready or d.waiting:
            return
        if not work_dir:
            raise BrowserError(f"{d.name} wasn't saved: the chat's folder can't be used")
        if m.get("folder") != chosen:
            where = chosen or "its own folder"
            raise BrowserError(f"{d.name} wasn't saved: the chat works in {where} now")
        d.waiting = True
        chat.tell()
        try:
            # The folder before the download, as browser_save does it: else they could wait for
            # each other.
            async with workspace.claim(Folder.at(work_dir, data).root, alone=False):
                await untaken(d)  # the model may be saving it
                if d.dropped:
                    return
                if d not in chat.downloads:
                    why = d.problem or "the model has saved it already"
                    raise BrowserError(f"{d.name} wasn't saved: {why}")
                folder = Folder.at(work_dir, data)  # it may be gone by now
                with chat.taking(d):
                    path = await settled(lambda halt: put(d, folder, ""))
                    if d in chat.downloads:
                        chat.downloads.remove(d)  # before anyone else can take it
        except (FileToolError, OSError) as exc:
            raise BrowserError(f"{d.name} couldn't be saved: {exc}") from exc
        except PlanChangedError:
            taken = "its name was taken meanwhile. Save it again"
            raise BrowserError(f"{d.name} couldn't be saved: {taken}") from None
        finally:
            d.waiting = False
            chat.tell()
        rel = folder.rel(path)
        # The pane may have connected again meanwhile.
        (chat.viewer or viewer).reply({"type": "saved", "path": rel, "folder": chosen})
        # Also if the model knows of the offer: it was told to save the file itself.
        where = chosen or "the chat's folder"
        name = "" if rel == d.name else f", as {rel}"
        chat.notes.append(f"The user saved {d.name} from the page into {where}{name}.")
    else:
        d.dropped = True
        if d.told:
            said = f"The user didn't want {d.name}: the page doesn't offer it any more."
            chat.notes.append(said)
    await chat.drop(d)


async def _save(viewer: Viewer, *args: Any) -> None:
    """`_file` by itself, so that the pane can be used while it waits."""
    try:
        await _file(viewer, *args)
    except (BrowserError, CdpError) as exc:
        (viewer.chat.viewer or viewer).reply({"type": "error", "message": str(exc)})
    except (KeyError, TypeError, ValueError):
        pass


@router.websocket("/chats/{chat_id}/browser")
async def browser_pane(ws: WebSocket, chat_id: str) -> None:
    found = await ws.app.state.chats.find(chat_id)
    await ws.accept()
    if found is None:
        await ws.close(4004)
        return
    chat = ws.app.state.browsers.of(chat_id, private=found[1].temporary)
    folder = await asyncio.to_thread(folder_of, found[1], ws.app.state.chats.files)
    files = ws.app.state.chats.files
    # A reply that is being written keeps the folder it began with.
    if not chat.has_folder or ws.app.state.generations.get(chat_id) is None:
        chat.use_folder(
            folder,
            files.uploads(chat_id) if folder and files else None,
            ws.app.state.data_dir,
            (ws.scope.get("server") or (None, None))[1],
        )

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
                m = json.loads(raw)
                if m.get("type") in ("save_file", "drop_file"):
                    # The chat may work in another folder by now.
                    now = await ws.app.state.chats.find(chat_id)
                    try:
                        folder = now and await asyncio.to_thread(folder_of, now[1], files)
                    except OSError:
                        folder = None
                    work_dir = str(folder) if folder else None
                    chosen = (now[1].work_dir if now else None) or ""
                    what = (viewer, m, work_dir, ws.app.state.data_dir, chosen)
                    if m["type"] == "save_file":
                        chat.browsers.later(_save(*what))
                    else:
                        await _file(*what)
                else:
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
