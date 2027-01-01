"""`/api/chats`: saved and temporary chats, their message trees, and streamed replies."""

from __future__ import annotations

import asyncio
import base64
import binascii
import contextlib
import copy
import hashlib
import logging
import sqlite3
from collections import OrderedDict
from collections.abc import AsyncIterator, Iterator
from typing import Annotated, Any, Literal
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field, StringConstraints

from .. import (
    checkpoints,
    endpoint_store,
    last_prompt,
    model_store,
    settings_store,
    side,
    skills,
    summary,
    workspace,
)
from ..agent_loop import cancel_calls
from ..browser import find_browser
from ..chat_files import TOOL_IMAGES, WORKSPACE, image_type
from ..chat_store import (
    Attachment,
    Chat,
    ChatGoneError,
    Chats,
    Message,
    MessageExistsError,
    SideOf,
    WithdrawnError,
    default_permissions,
    new_id,
    now,
    path_to,
)
from ..context_fit import from_stats
from ..documents import MAX_DOCUMENT_BYTES, DocumentError, extract, is_scan, kind_of
from ..generation import (
    THINK_MODES,
    ChatBusyError,
    Generation,
    Generations,
    Store,
    history_for,
    new_reply,
    older_parts,
    provisional_title,
    run_reply,
)
from ..guard import is_loopback
from ..llm.client import UpstreamError
from ..settle import settled
from ..tools import question
from ..tools import skill as skill_tool
from ..tools.files import lock
from ..tools.registry import SETTLED, bare, one_each
from ..work_dir import FolderError, check_folder, folder_of, has_folder, show_folder
from .endpoints import model_info

log = logging.getLogger(__name__)
router = APIRouter()

SSE_HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}


class SideIn(BaseModel):
    chat_id: str
    message_id: str
    # Empty: it goes on from the message, a reply, about nothing in particular.
    quote: Annotated[str, StringConstraints(strip_whitespace=True)] = ""


NEW_ID = r"^[0-9a-f]{32}$"


class ChatCreate(BaseModel):
    # The id the chat gets. The client may see the chat before it has the answer to this.
    new_id: str | None = Field(default=None, pattern=NEW_ID)
    temporary: bool = False
    # Makes a side chat about a passage of another chat, or going on from a reply. Always temporary.
    side: SideIn | None = None
    title: str | None = Field(default=None, max_length=200)
    endpoint_id: str | None = None
    model_id: str | None = None
    system_prompt: str | None = None
    params: dict[str, Any] | None = None
    # Tool name → on/off for this chat; tools not listed use their default.
    tools: dict[str, bool] | None = None
    # Skill name → on/off for this chat; skills not listed follow Settings.
    skills: dict[str, bool] | None = Field(default=None, max_length=1000)
    # As in ChatPatch. If not given: `default_permissions`, and for a side chat its main chat's.
    allow_tools: list[str] | None = Field(default=None, max_length=1000)
    # The folder on the computer the chat works in (saved chats only).
    work_dir: str | None = Field(default=None, max_length=4096)


class EditOrder(BaseModel):
    """Which change of a chat's settings it is, of a client that numbers them. An earlier one that
    comes after a later one isn't done: the client may have given up on it. Except one that only
    has tools ask: that is always safe."""

    by: str = Field(max_length=64)
    n: int


class ChatPatch(BaseModel):
    title: str | None = Field(default=None, max_length=200)
    endpoint_id: str | None = None
    model_id: str | None = None
    # null resets to the app default.
    system_prompt: str | None = None
    params: dict[str, Any] | None = None
    # Tool name → on/off; null resets every tool to its default.
    tools: dict[str, bool] | None = None
    # Skill name → on/off; null makes every skill follow Settings.
    skills: dict[str, bool] | None = Field(default=None, max_length=1000)
    # Tools that run without asking in this chat, and as "auto:<name>" those where the model
    # decides which calls ask; null clears the list.
    allow_tools: list[str] | None = Field(default=None, max_length=1000)
    # Tools to take out of that list, as it is by then: a whole list may be out of date.
    ask_tools: list[str] = Field(default_factory=list, max_length=1000)
    # Tools to add to it, likewise. One that is in `ask_tools` too asks.
    permit_tools: list[str] = Field(default_factory=list, max_length=1000)
    active_leaf_id: str | None = None
    # With active_leaf_id: the newest message the client knows. If the chat has a newer one, the
    # choice is out of date (it came late), and the leaf stays.
    newest_id: str | None = None
    pinned: bool | None = None
    # null or "" goes back to the chat's own workspace.
    work_dir: str | None = Field(default=None, max_length=4096)
    edit: EditOrder | None = None


class FolderIn(BaseModel):
    path: str = Field(max_length=4096)


class SendMessage(BaseModel):
    content: str = ""
    # Files uploaded with POST /chats/{id}/attachments, in the order they were attached.
    attachments: list[str] = Field(default_factory=list, max_length=20)
    # Omit to continue from the active leaf. Set it (null for the first message) to branch:
    # editing a message sends its new text with the edited message's parent.
    parent_id: str | None = None
    endpoint_id: str | None = None
    model: str | None = None
    # The id the new message gets. If the connection breaks, the client can tell by it whether the
    # message was taken.
    new_id: str | None = Field(default=None, pattern=NEW_ID)


class Regenerate(BaseModel):
    # An assistant message gets a new sibling; a user message gets a new reply.
    message_id: str
    endpoint_id: str | None = None
    model: str | None = None
    # Use that model for this reply only; the chat keeps its own.
    once: bool = False
    # The id the new reply gets, as in SendMessage.
    new_id: str | None = Field(default=None, pattern=NEW_ID)


class ToolApproval(BaseModel):
    call_id: str
    # The reply the call is in, and the question that was shown (`tool_status`), so that a late
    # answer can't reach another one.
    message_id: str
    approval_id: str
    approve: bool
    # Also run this tool without asking for the rest of the chat.
    always: bool = False
    # With `always`: the `always_id` of the latest `tool_status`, if it had one. It is a new one
    # after the tool was set to ask again, so that an answer from before that doesn't undo it.
    always_id: str | None = None
    # The user checked what the earlier calls did that the card warned of: no more warning.
    settled: bool = False
    # The answer, when the call is a question (tools/question.py).
    answer: str | None = Field(default=None, max_length=20_000)


# Images models can take; anything else must be a UTF-8 text file.
IMAGE_TYPES = {"image/png", "image/jpeg", "image/webp", "image/gif"}
MAX_IMAGE_BYTES = 20 * 1024 * 1024
MAX_TEXT_BYTES = 20 * 1024 * 1024
# A document's text is kept up to this, still more than a model is sent (TEXT_FILE_LIMIT).
MAX_DOCUMENT_CHARS = 500_000


class AttachmentIn(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    mime: str = Field(default="", max_length=200)
    # The file, base64-encoded.
    data: str


class DocumentIn(BaseModel):
    name: str
    # The file, base64-encoded.
    data: str


class DeleteMany(BaseModel):
    ids: list[str] = Field(max_length=10_000)


class DeleteAll(BaseModel):
    confirm: Literal["delete all"]


def _check_params(params: dict[str, Any] | None) -> dict[str, Any] | None:
    """`think` is kept with the sampling params: "on" / "off"; "auto" removes it."""
    if not params or "think" not in params:
        return params
    think = params["think"]
    if think is not None and think not in THINK_MODES:
        raise HTTPException(422, "think must be auto, on or off")
    if think in (None, "auto"):
        params = {k: v for k, v in params.items() if k != "think"}
    return params


async def _work_dir(request: Request, path: str) -> str:
    try:
        # A folder on the network can take a while.
        return await asyncio.to_thread(check_folder, path, request.app.state.data_dir)
    except FolderError as exc:
        raise HTTPException(422, str(exc)) from None


def _chats(request: Request) -> Chats:
    return request.app.state.chats


def _gens(request: Request) -> Generations:
    return request.app.state.generations


async def _find(request: Request, chat_id: str) -> tuple[Store, Chat]:
    found = await _chats(request).find(chat_id)
    if found is None:
        raise HTTPException(404, "Chat not found")
    return found


# Status of an error that means for certain that nothing was saved. Any other from 500 on doesn't.
NOT_SAVED = 507


def _message_json(m: Message, running: Generation | None) -> dict[str, Any]:
    data = m.to_json()
    stats = m.stats or {}
    if stats.get("status") == "streaming" and (running is None or running.message_id != m.id):
        # The app stopped while this reply was streaming.
        data["stats"] = {**stats, "status": "error", "error": "The reply was interrupted"}
        cancel_calls(data["tool_calls"] or [])
    return data


def _settings_json(request: Request, chat: Chat) -> dict[str, Any]:
    """A chat as it is at this moment: `chat` was read or saved while holding the `permissions`
    that are still held."""
    gens = _gens(request)
    gen = gens.get(chat.id)
    return {
        **chat.to_json(),
        # Which of two such answers is newer (Generations.moment).
        "as_of": gens.moment(),
        # The calls' questions that are open.
        "asking": gen.approvals.questions() if gen else [],
    }


async def _chat_json(
    request: Request, store: Store, chat: Chat, settings: dict[str, Any]
) -> dict[str, Any]:
    gens = _gens(request)
    running, preparing = gens.get(chat.id), gens.preparing(chat.id)
    messages = await store.messages(chat.id)
    running = running or gens.get(chat.id)  # one may have begun meanwhile
    preparing = preparing or gens.preparing(chat.id)
    shown = [_message_json(m, running) for m in messages]
    parts = await older_parts(store, chat.id, messages)
    for m in shown:
        if m["id"] in parts:
            m["stats"] = {**m["stats"], "context_parts": parts[m["id"]]}
    return {
        **settings,
        "messages": shown,
        "generating": running is not None,
        "generating_id": running.message_id if running else None,
        # The `new_id` it was sent for.
        "generating_for": running.request_id if running else None,
        # One is about to be: there may be messages, or a reply, that aren't in `messages` yet.
        "preparing": preparing and running is None,
    }


# --- chats -----------------------------------------------------------------------------


@router.get("/chats")
async def list_chats(request: Request, q: str | None = None) -> list[dict[str, Any]]:
    """Saved chats: pinned first, then by last activity. `q` matches titles and message text."""
    out = []
    for c in await _chats(request).saved.list(q):
        gen = _gens(request).get(c.id)
        out.append(
            {
                **c.summary(),
                "generating": gen is not None,
                "generating_id": gen.message_id if gen else None,
                "needs_approval": gen is not None and bool(gen.approvals.pending()),
            }
        )
    return out


@router.post("/chats", status_code=201)
async def create_chat(request: Request, body: ChatCreate) -> dict[str, Any]:
    fields = body.model_dump(exclude={"new_id", "temporary", "side"}, exclude_none=True)
    if body.new_id and await _chats(request).find(body.new_id):
        raise HTTPException(409, "There is a chat with this id")
    if "params" in fields:
        fields["params"] = _check_params(fields["params"])
    if "allow_tools" in fields:
        fields["allow_tools"] = one_each(fields["allow_tools"] or [])
    if body.work_dir:
        if body.temporary or body.side:
            raise HTTPException(422, "A temporary chat can't work in a folder")
        fields["work_dir"] = await _work_dir(request, body.work_dir)
    else:
        fields.pop("work_dir", None)
    if body.side:
        store, main = await _find(request, body.side.chat_id)
        if main.side:
            raise HTTPException(422, "A side chat can't have its own side chat")
        about = await store.message(main.id, body.side.message_id)
        if about is None:
            raise HTTPException(404, "Message not found")
        if not body.side.quote and about.role != "assistant":
            raise HTTPException(422, "Only a reply can be gone on from")
        # What isn't given is as in the chat: a request that differs from that chat's has the
        # server read the whole conversation again (side.py).
        for name in ("system_prompt", "params", "tools", "skills"):
            if name not in body.model_fields_set:
                fields[name] = copy.deepcopy(getattr(main, name))
        # What the user allowed in the chat holds next to it too.
        fields.setdefault("allow_tools", list(main.allow_tools))
        fields["side"] = SideOf(**body.side.model_dump())
    fields.setdefault("allow_tools", default_permissions())
    chat = await _chats(request).create(chat_id=body.new_id, temporary=body.temporary, **fields)
    return {**chat.to_json(), "messages": [], "generating": False}


@router.post("/folders/check")
async def check_work_dir(request: Request, body: FolderIn) -> dict[str, str]:
    """The folder as a chat would store it, or 422 saying why it can't be one."""
    return {"path": await _work_dir(request, body.path)}


@router.get("/chats/{chat_id}")
async def get_chat(request: Request, chat_id: str) -> dict[str, Any]:
    store, _ = await _find(request, chat_id)
    await _try_finish_undo(request, store, chat_id)
    for _ in range(3):
        # A permission that is being saved counts, though the client that asked for it may be gone.
        async with _gens(request).permissions(chat_id):
            store, chat = await _find(request, chat_id)  # it may have been kept or deleted by now
            settings = _settings_json(request, chat)
        full = await _chat_json(request, store, chat, settings)
        leaf = chat.active_leaf_id
        if leaf is None or any(m["id"] == leaf for m in full["messages"]):
            break
        # It went in between.
    return full


@router.patch("/chats/{chat_id}")
async def update_chat(request: Request, chat_id: str, body: ChatPatch) -> dict[str, Any]:
    store, found = await _find(request, chat_id)
    fields = body.model_dump(exclude_unset=True)
    if "work_dir" in fields:
        if not fields["work_dir"]:
            fields["work_dir"] = None
        elif found.temporary:
            raise HTTPException(422, "A temporary chat can't work in a folder")
        else:
            fields["work_dir"] = await _work_dir(request, fields["work_dir"])
    if "title" in fields:
        title = (fields["title"] or "").strip()
        if not title:
            raise HTTPException(422, "Title can't be empty")
        fields["title"] = title
    newest = fields.pop("newest_id", None)
    fields.pop("edit", None)
    ask = fields.pop("ask_tools", [])
    permit = fields.pop("permit_tools", [])
    leaf = fields.get("active_leaf_id")
    if leaf is not None and await store.message(chat_id, leaf) is None:
        raise HTTPException(422, "No such message in this chat")
    if fields.get("active_leaf_id", "") is None:
        del fields["active_leaf_id"]
    if "params" in fields:
        fields["params"] = _check_params(fields["params"]) or {}
    if "allow_tools" in fields:
        fields["allow_tools"] = one_each(fields["allow_tools"] or [])
    for k in ("endpoint_id", "model_id", "pinned"):
        if k in fields and fields[k] is None:
            del fields[k]

    async def save() -> Chat | None:
        store, _ = await _find(request, chat_id)  # it may have been kept meanwhile
        return await store.update(chat_id, newest=newest, **fields)

    gens = _gens(request)
    async with gens.permissions(chat_id):
        if edit := body.edit:
            edits = _chats(request).edits.setdefault(chat_id, {})
            takes = fields == {"allow_tools": []} or (bool(ask) and not fields)
            only_asks = takes and not permit
            if edit.n < edits.get(edit.by, 0) and not only_asks:
                raise HTTPException(409, "This was changed again since")
            edits[edit.by] = max(edit.n, edits.get(edit.by, 0))
        if "allow_tools" in fields or ask or permit:
            _, latest = await _find(request, chat_id)
            before = latest.allow_tools
            whole = "allow_tools" in fields
            ask, anew = {bare(t) for t in ask}, {bare(t) for t in permit}
            kept = [t for t in fields.get("allow_tools", before) if bare(t) not in anew]
            allowed = [t for t in one_each([*kept, *permit]) if bare(t) not in ask]
            fields["allow_tools"] = allowed
            # Allowed anew: also if the reply asks though it was saved.
            before = [t for t in before if t not in permit]
            if gen := gens.get(chat_id):
                for status in gen.approvals.ask_again(
                    lambda t: (
                        t in ask or (whole and t not in allowed) or (t in anew and t not in allowed)
                    )
                ):
                    await gen.emit("tool_status", status)
            chat = await gens.permit(chat_id, before, fields["allow_tools"], save)
        else:
            chat = await save()
        if chat is None:
            raise HTTPException(404, "Chat not found")
        return _settings_json(request, chat)


BUSY = "A reply is already being written in this chat"


@contextlib.contextmanager
def _claim(request: Request, chat_id: str) -> Iterator[None]:
    """Have the chat to oneself while changing it."""
    try:
        with _gens(request).claim(chat_id):
            yield
    except ChatBusyError:
        raise HTTPException(409, BUSY) from None


@contextlib.asynccontextmanager
async def _claim_for(request: Request, chat_id: str, request_id: str) -> AsyncIterator[None]:
    """Have the chat to oneself while preparing a reply in it, for what was sent as `request_id`."""
    try:
        with _gens(request).claim(chat_id, request_id):
            yield
    except ChatBusyError:
        # Maybe with this very request, or with a later one.
        store, _ = await _find(request, chat_id)
        known = _gens(request).has(chat_id, request_id)
        if known or await store.message(chat_id, request_id) is not None:
            raise HTTPException(409, SENT_ALREADY) from None
        raise HTTPException(409, BUSY) from None


STILL_BUSY = "A reply is still finishing a change. Try again in a moment."


@contextlib.asynccontextmanager
async def _deleting(request: Request, ids: list[str]) -> AsyncIterator[None]:
    """For deleting chats: stops the replies being written in them and in their side chats, keeps
    new ones from starting, and closes their browser tabs."""
    chat_ids = [*ids, *_chats(request).temp.sides_of(ids)]
    try:
        async with _gens(request).take_over(chat_ids):
            for chat_id in chat_ids:
                await request.app.state.browsers.forget(chat_id)
            yield
    except ChatBusyError:
        raise HTTPException(409, STILL_BUSY) from None


@router.delete("/chats/{chat_id}", status_code=204)
async def delete_chat(request: Request, chat_id: str) -> Response:
    await _find(request, chat_id)
    async with _deleting(request, [chat_id]):
        await _chats(request).delete([chat_id])
    return Response(status_code=204)


@router.delete("/chats/{chat_id}/temporary", status_code=204)
async def discard_chat(request: Request, chat_id: str) -> Response:
    """Delete a temporary chat that was left. One that was kept meanwhile stays, whatever the
    client knows of that."""
    chats = _chats(request)
    await chats.moved(chat_id)
    if chat_id in chats.temp:
        ids = [chat_id, *chats.temp.sides_of([chat_id])]
        try:
            async with _gens(request).take_over(ids):  # waits if it is being kept
                if chat_id in chats.temp:
                    for i in ids:
                        await request.app.state.browsers.forget(i)
                    await chats.temp.delete(ids)
                    chats.attempts.pop(chat_id, None)
                    chats.edits.pop(chat_id, None)
        except ChatBusyError:
            raise HTTPException(409, STILL_BUSY) from None
    return Response(status_code=204)


@router.post("/chats/delete")
async def delete_chats(request: Request, body: DeleteMany) -> dict[str, Any]:
    ids = list(dict.fromkeys(body.ids))
    async with _deleting(request, ids):
        return {"deleted": await _chats(request).delete(ids)}


@router.delete("/chats")
async def delete_all_chats(request: Request, body: DeleteAll) -> dict[str, Any]:
    chats = _chats(request)
    ids = [c.id for c in await chats.saved.list()]
    async with _deleting(request, ids):
        await chats.temp.delete(chats.temp.sides_of(ids))
        return {"deleted": await chats.saved.delete_all()}


class KeepIn(BaseModel):
    # Which try it is, of a client that asks again when it gets no answer. An earlier one that comes
    # after a later one isn't done: the client may have been told since that the chat isn't saved.
    attempt: int = 0


@router.post("/chats/{chat_id}/keep")
async def keep_chat(request: Request, chat_id: str, body: KeepIn | None = None) -> dict[str, Any]:
    """Turn a temporary chat into a saved one. Can be asked for again. It isn't saved after a 4xx or
    a 507; after another error it may be."""
    _, chat = await _find(request, chat_id)
    if chat.side:
        raise HTTPException(422, "A side chat can't be kept")

    async def keep() -> Chat | None:
        _, latest = await _find(request, chat_id)  # not in the middle of an earlier request for it
        if not latest.temporary:
            return latest
        attempt = body.attempt if body else 0
        if attempt < _chats(request).attempts.get(chat_id, 0):
            raise HTTPException(409, "This was asked for again since")
        _chats(request).attempts[chat_id] = attempt
        with _claim(request, chat_id):
            try:
                return await _chats(request).keep(chat_id)
            except Exception:
                if chat_id not in _chats(request).temp:
                    raise
                log.exception("Keeping a chat failed")
                raise HTTPException(NOT_SAVED, "The chat couldn't be saved") from None

    async def keep_alone() -> dict[str, Any]:
        async with _gens(request).permissions(chat_id):
            kept = await keep()
            if kept is None:
                raise HTTPException(404, "Chat not found")
            return _settings_json(request, kept)

    # Also if the request is given up: the chat is always in one of the two places.
    return await asyncio.shield(keep_alone())


class ForkIn(BaseModel):
    # The reply the new chat's history ends with.
    message_id: str


@router.post("/chats/{chat_id}/fork", status_code=201)
async def fork_chat(request: Request, chat_id: str, body: ForkIn) -> dict[str, Any]:
    """A new chat with the same history up to a reply: the messages that lead to it, without other
    versions of them. This chat stays as it is, and may be writing a later reply meanwhile."""
    _, chat = await _find(request, chat_id)
    if chat.side:
        raise HTTPException(422, "A side chat can't be forked")
    if chat.temporary:
        raise HTTPException(422, "A temporary chat can't be forked. Keep it first")
    try:
        with _gens(request).forking(chat_id):
            fork = await _fork(request, chat_id, body.message_id)
    except ChatBusyError:
        raise HTTPException(409, "This chat is being changed: try again after that") from None
    except ChatGoneError:
        raise HTTPException(404, "Chat not found") from None
    except OSError as exc:
        await _find(request, chat_id)  # its files may be gone because it is
        log.warning("Forking chat %s: %s", chat_id, exc)
        raise HTTPException(NOT_SAVED, "The chat's files couldn't be copied") from None
    return fork.to_json()


async def _fork(request: Request, chat_id: str, message_id: str) -> Chat:
    chats, gens = _chats(request), _gens(request)
    # The copy can't be given the note of an undo later, so it must be there now.
    if await _undo_unnoted(request, chat_id):
        with gens.claim(chat_id):
            await _finish_undo(request, chats.saved, chat_id)

    def check_written(status: str | None = None) -> None:
        gen = gens.get(chat_id)
        # A reply is in the database a moment before it runs.
        if (
            (gen is not None and gen.message_id == message_id)
            or gens.preparing(chat_id, message_id)
            or (status == "streaming" and gens.preparing(chat_id))
        ):
            raise HTTPException(409, "Wait for the reply to finish, or stop it, first")

    check_written()  # also before reading it: it may end meanwhile
    _, chat = await _find(request, chat_id)
    path = path_to(await chats.saved.messages(chat_id), message_id)
    if not path:
        raise HTTPException(404, "Message not found")
    if path[-1].role != "assistant":
        raise HTTPException(422, "Only a reply can be forked from")
    check_written((path[-1].stats or {}).get("status"))
    for m in path:
        settled_json = _message_json(m, None)  # one that broke off isn't being written
        m.stats, m.tool_calls = settled_json["stats"], settled_json["tool_calls"]
    own = chats.files.folder(chat_id) / WORKSPACE if chats.files else None
    if own is not None and workspace.busy(own):
        raise HTTPException(409, "Something is running in this chat's folder: try after that")
    async with workspace.claim(own, alone=True):
        return await chats.saved.fork(chat, path)


# --- attachments -----------------------------------------------------------------------

FILE_HEADERS = {
    "Cache-Control": "private, max-age=31536000, immutable",
    "X-Content-Type-Options": "nosniff",
    # An SVG opened on its own runs no scripts.
    "Content-Security-Policy": "default-src 'none'; img-src 'self'; "
    "style-src 'unsafe-inline'; sandbox",
}


def _attachment_mime(name: str, mime: str, data: bytes) -> str:
    mime = mime.lower().split(";")[0].strip()
    if mime in IMAGE_TYPES:
        if len(data) > MAX_IMAGE_BYTES:
            raise HTTPException(413, "Images can be up to 20 MB")
        return mime
    if mime.startswith("image/"):
        raise HTTPException(415, "Images must be PNG, JPEG, WebP or GIF")
    if len(data) > MAX_TEXT_BYTES:
        raise HTTPException(413, "Text files can be up to 20 MB")
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        raise HTTPException(415, f"{name} isn't an image or a text file") from None
    if b"\x00" in data:
        raise HTTPException(415, f"{name} isn't an image or a text file")
    return "text/plain"


def _decode(data: str) -> bytes:
    try:
        return base64.b64decode(data, validate=True)
    except (binascii.Error, ValueError):
        raise HTTPException(422, "data must be base64") from None


# Texts of documents just added to a message, by hash: they are uploaded when it is sent.
_texts: OrderedDict[str, str] = OrderedDict()


async def _document_text(name: str, data: bytes) -> str:
    """A document's text; "" for a scan."""
    if len(data) > MAX_DOCUMENT_BYTES:
        raise HTTPException(413, "Documents can be up to 20 MB")
    key = f"{kind_of(name)}:{hashlib.sha256(data).hexdigest()}"
    text = _texts.pop(key, None)
    if text is None:
        try:
            text = await asyncio.to_thread(extract, name, data)
        except DocumentError as exc:
            if not is_scan(name, exc):
                raise HTTPException(422, str(exc)) from None
            text = ""
    _texts[key] = text = text[:MAX_DOCUMENT_CHARS]
    while len(_texts) > 10:
        _texts.popitem(last=False)
    return text


@router.post("/document-text")
async def document_text(body: DocumentIn) -> dict[str, Any]:
    """The text of a PDF, Word, Excel or PowerPoint file. The composer asks for it when one is
    attached, so problems and the text's length show before the message is sent."""
    text = await _document_text(body.name, _decode(body.data))
    return {"text": text, "scan": not text}


def _is_document(name: str, data: bytes) -> bool:
    """By its first bytes too: a text file may be called anything."""
    kind = kind_of(name)
    if kind == "pdf":
        return b"%PDF-" in data[:1024]
    return kind is not None and data.startswith((b"PK", b"\xd0\xcf\x11\xe0"))


@router.post("/chats/{chat_id}/attachments", status_code=201)
async def upload_attachment(request: Request, chat_id: str, body: AttachmentIn) -> dict[str, Any]:
    """Store a file for the next message. Images: PNG, JPEG, WebP, GIF. PDF and Office files,
    kept with their text. Else UTF-8 text."""
    await _find(request, chat_id)
    data, name = _decode(body.data), body.name.strip()
    document = data if _is_document(name, data) else None
    a = Attachment(
        id=new_id(),
        chat_id=chat_id,
        name=name,
        mime="text/plain" if document else _attachment_mime(name, body.mime, data),
        size=len(data),
        data=(await _document_text(name, data)).encode() if document else data,
        created_at=now(),
        document=document,
    )
    store, _ = await _find(request, chat_id)  # it may have been kept meanwhile
    await store.add_attachment(a)
    return a.meta()


@router.get("/chats/{chat_id}/attachments/{attachment_id}")
async def get_attachment(request: Request, chat_id: str, attachment_id: str) -> Response:
    store, _ = await _find(request, chat_id)
    found = await store.attachments(chat_id, [attachment_id])
    if not found:
        raise HTTPException(404, "Attachment not found")
    a = found[0]
    if a.document is not None and not a.data:  # a scan has no text to show
        return Response(
            a.document,
            media_type="application/octet-stream",
            headers={
                **FILE_HEADERS,
                "Content-Disposition": f"attachment; filename*=UTF-8''{quote(a.name)}",
            },
        )
    return Response(
        a.data,
        media_type=a.mime if a.is_image else "text/plain; charset=utf-8",
        headers=FILE_HEADERS,
    )


def _same_computer(request: Request) -> bool:
    """Whether the browser runs on the computer the app runs on."""
    if request.client is None:
        return False
    server = request.scope.get("server")
    host = request.client.host
    return is_loopback(host) or (server is not None and host == server[0])


@router.post("/chats/{chat_id}/open-folder", status_code=204)
async def open_folder(request: Request, chat_id: str) -> Response:
    """Show the folder the chat works in, picked or its own, in the system's file manager."""
    _, chat = await _find(request, chat_id)
    if not _same_computer(request):
        raise HTTPException(403, "The folder can only be opened on the computer the app runs on")

    def show() -> None:
        folder = folder_of(chat, _chats(request).files)
        if folder is None:
            raise HTTPException(422, "This chat has no folder")
        if not folder.is_dir():
            raise HTTPException(404, f"There's no folder {folder} anymore")
        show_folder(folder)

    try:
        await asyncio.to_thread(show)
    except OSError as exc:
        raise HTTPException(500, f"The folder couldn't be opened: {exc}") from None
    return Response(status_code=204)


@router.get("/chats/{chat_id}/made-files")
async def get_made_file(request: Request, chat_id: str, path: str) -> FileResponse:
    """A file made in the chat's own workspace (`meta.files[].path` of a run_python call), as it
    is now: a later run may have changed it."""
    await _find(request, chat_id)
    files = _chats(request).files
    found = await asyncio.to_thread(files.made, chat_id, path) if files else None
    if found is None:
        raise HTTPException(404, "This file isn't there anymore")
    return FileResponse(
        found,
        media_type="application/octet-stream",
        filename=found.name,
        headers={**FILE_HEADERS, "Cache-Control": "no-store"},
    )


@router.get("/chats/{chat_id}/tool-images/{file}")
async def get_tool_image(request: Request, chat_id: str, file: str) -> Response:
    """An image a tool returned (`meta.images[].file` of its call)."""
    await _find(request, chat_id)
    files = _chats(request).files
    mime = image_type(file)
    if files is None or mime is None:
        raise HTTPException(404, "Image not found")
    try:
        data = await asyncio.to_thread((files.folder(chat_id) / TOOL_IMAGES / file).read_bytes)
    except OSError:
        raise HTTPException(404, "Image not found") from None
    return Response(data, media_type=mime, headers=FILE_HEADERS)


# --- replies ---------------------------------------------------------------------------


async def _endpoint_and_model(
    request: Request, chat: Chat, endpoint_id: str | None, model: str | None
) -> tuple[endpoint_store.Endpoint, str]:
    endpoint_id = endpoint_id or chat.endpoint_id
    model = model or chat.model_id
    if not endpoint_id or not model:
        raise HTTPException(422, "Choose a model first")
    ep = await endpoint_store.get(request.app.state.db, endpoint_id)
    if ep is None:
        raise HTTPException(404, "Endpoint not found")
    return ep, model


def _stream(gen: Generation) -> StreamingResponse:
    # A client disconnect only ends this subscription; the reply keeps running and is saved.
    return StreamingResponse(gen.subscribe(), media_type="text/event-stream", headers=SSE_HEADERS)


async def _main_of(request: Request, store: Store, chat: Chat) -> tuple[Store, Chat]:
    """The chat a side chat is about; any other chat itself."""
    if not chat.side:
        return store, chat
    found = await _chats(request).find(chat.side.chat_id)
    if found is None:
        raise HTTPException(404, "The chat this is about no longer exists")
    return found


async def _start_reply(
    request: Request,
    store: Store,
    chat: Chat,
    parent: Message,
    ep: endpoint_store.Endpoint,
    model: str,
    *,
    user_message: Message | None = None,
    title_from: str | None = None,
    reply_id: str | None = None,
) -> StreamingResponse:
    chat_files = _chats(request).files
    # A side chat gets what the chat it is about has, so its requests begin the same (side.py).
    main_store, main = await _main_of(request, store, chat)
    work_dir = await asyncio.to_thread(folder_of, main, chat_files)
    history = await history_for(store, chat.id, parent.id)
    files: dict[str, Attachment] = {}
    db = request.app.state.db
    settings = await settings_store.for_reply(db)
    # The chat's own switches count over the app's, for the prompt and the skill tool alike.
    settings["skills_off"] = sorted(skills.off_in_chat(settings, chat.skills))
    info = await model_info(request, ep, model)
    # A model marked as not handling tools gets none (Settings, Models).
    tools = (
        request.app.state.tools.enabled(settings, chat.tools, folder=has_folder(main, chat_files))
        if model_store.caps_of(info)["tools"]
        else []
    )
    if not await asyncio.to_thread(find_browser):
        tools = [t for t in tools if t.group != "Browser"]
    if chat.side:
        told = side.limits(tools, settings, work_dir is not None, not main.work_dir)
        tools = side.limited(tools, settings)
        history, files = await side.context(main_store, chat.side, history, told)

    browser = None
    if not chat.side and any(t.name == "browser_open" for t in tools):
        browser = request.app.state.browsers.of(chat.id, private=chat.temporary)
        browser.use_folder(
            work_dir,
            chat_files.uploads(chat.id) if work_dir and chat_files else None,
            request.app.state.data_dir,
            (request.scope.get("server") or (None, None))[1],
        )

    # Last, so that a failure before this leaves no empty reply behind.
    where = None if work_dir is None or chat.side else chat.work_dir or ""
    reply = new_reply(chat.id, parent.id, model, where)
    reply.id = reply_id or reply.id
    await _add_message(store, reply)
    gen = Generation(chat.id, reply.id)
    gen.request_id = user_message.id if user_message is not None else reply.id
    if user_message is not None:
        await gen.emit("user_message", user_message.to_json())
    start = {
        "message_id": reply.id,
        "parent_id": parent.id,
        "model": model,
        "created_at": reply.created_at,
        "folder": where,
    }
    await gen.emit("message_start", start)
    title_from = _gens(request).take_title(chat.id) or title_from

    async def run(g: Generation) -> None:
        await run_reply(
            g,
            store=store,
            chat=chat,
            reply=reply,
            history=history,
            ep=ep,
            model=model,
            http=request.app.state.http,
            settings=settings,
            title_from=title_from,
            tools=tools,
            data_dir=request.app.state.data_dir,
            model_info=info,
            files=files,
            folder=chat_files.folder(main.id) if chat_files and not main.temporary else None,
            work_dir=work_dir,
            own_folder=not main.work_dir and work_dir is not None,
            browser=browser,
        )

    gens = _gens(request)
    async with gens.permissions(chat.id):
        # Not as they were when preparing began: the user may have taken some back since.
        latest = await store.get(chat.id)
        gen.approvals.allowed = set(latest.allow_tools if latest else [])
        return _stream(gens.start(gen, run))


@router.post("/chats/{chat_id}/summary")
async def summarize_chat(request: Request, chat_id: str) -> dict[str, Any]:
    """A summary of the active branch, to start a new chat from ("Continue in a new chat")."""
    store, chat = await _find(request, chat_id)
    await _try_finish_undo(request, store, chat_id)
    if not chat.active_leaf_id:
        raise HTTPException(422, "There's nothing to summarise yet")
    ep, model = await _endpoint_and_model(request, chat, None, None)
    history = await history_for(store, chat.id, chat.active_leaf_id)
    info = await model_info(request, ep, model) or {}
    settings = await settings_store.get_all(request.app.state.db)
    seconds = float((settings.get("timeouts") or {}).get("first_token") or 600)
    try:
        text = await summary.summarize(
            request.app.state.http,
            ep,
            model,
            history,
            context_len=info.get("context_len"),
            seconds=seconds,
            kind=info.get("kind"),
        )
    except UpstreamError as exc:
        raise HTTPException(502, f"Couldn't write the summary: {exc}") from exc
    return {"summary": text, "title": chat.title}


async def _picked_skill(
    request: Request, store: Store, chat: Chat, text: str
) -> dict[str, str] | None:
    """The skill a message picks with `/name`, as a part of the message. Only one the chat uses:
    anything else is sent as it was typed."""
    if not text.lstrip().startswith("/"):
        return None
    settings = await settings_store.get_all(request.app.state.db)
    _, main = await _main_of(request, store, chat)  # a side chat has that one's skills
    work_dir = await asyncio.to_thread(folder_of, main, _chats(request).files)
    on = request.app.state.tools.enabled(settings, chat.tools, folder=work_dir is not None)
    if not any(t.name == "skill" for t in on):
        return None

    def find() -> dict[str, str] | None:
        off = skills.off_in_chat(settings, chat.skills)
        found = skills.picked(text, skills.find(request.app.state.data_dir, work_dir, off))
        return skill_tool.with_message(found) if found else None

    try:
        return await asyncio.to_thread(find)
    except ValueError as e:
        raise HTTPException(422, f"The skill can't be used: {e}") from None


SENT_ALREADY = "This was sent already"
STOPPED_FIRST = "This was stopped before it began"


async def _check_new(request: Request, store: Store, chat_id: str, message_id: str) -> None:
    """Whether something sent with this id may (still) begin."""
    if await store.message(chat_id, message_id) is not None:
        raise HTTPException(409, SENT_ALREADY)
    # Also checked when the message is added; no work until then for what can't be.
    if await store.is_withdrawn(chat_id, message_id) or _gens(request).stopped_first(chat_id):
        raise HTTPException(409, STOPPED_FIRST)


async def _add_message(store: Store, message: Message) -> None:
    try:
        await store.add_message(message)
    except MessageExistsError:
        raise HTTPException(409, SENT_ALREADY) from None
    except WithdrawnError:
        raise HTTPException(409, STOPPED_FIRST) from None


@router.post("/chats/{chat_id}/messages")
async def send_message(request: Request, chat_id: str, body: SendMessage) -> StreamingResponse:
    """Add a user message and stream the reply (SSE)."""
    body.new_id = body.new_id or new_id()  # by which others can tell that it is being prepared
    async with _claim_for(request, chat_id, body.new_id):
        store, chat = await _find(request, chat_id)
        await _check_new(request, store, chat_id, body.new_id)
        await _finish_undo(request, store, chat_id)
        ep, model = await _endpoint_and_model(request, chat, body.endpoint_id, body.model)

        parent_id = body.parent_id if "parent_id" in body.model_fields_set else chat.active_leaf_id
        if parent_id is not None and await store.message(chat_id, parent_id) is None:
            raise HTTPException(422, "No such message in this chat")

        if not body.content.strip() and not body.attachments:
            raise HTTPException(422, "Write a message or attach a file")
        content: Any = body.content
        picked = await _picked_skill(request, store, chat, body.content)
        if picked:
            content = [{"type": "text", "text": body.content}, picked]
        if body.attachments:
            ids = list(dict.fromkeys(body.attachments))
            found = {a.id: a for a in await store.attachments(chat_id, ids)}
            missing = [i for i in ids if i not in found]
            if missing:
                raise HTTPException(422, "Attachment not found in this chat")
            content = [
                *([{"type": "text", "text": body.content}] if body.content.strip() else []),
                *([picked] if picked else []),
                *(found[i].meta() for i in ids),
            ]
        user = Message(
            id=body.new_id,
            chat_id=chat_id,
            parent_id=parent_id,
            role="user",
            content=content,
            created_at=now(),
        )
        await _check_new(request, store, chat_id, body.new_id)  # preparing took a while
        await _add_message(store, user)

        fields: dict[str, Any] = {"endpoint_id": ep.id, "model_id": model}
        title_from = None
        if not chat.title:
            # Shown right away; the model's own title replaces it once the first reply is done.
            names = (
                [p["name"] for p in content if p.get("type") == "attachment"]
                if body.attachments
                else []
            )
            first = body.content.strip() or ", ".join(names)
            fields["title"] = provisional_title(first)
            if parent_id is None and not chat.temporary:
                title_from = first
        updated = await store.update(chat_id, touch=True, **fields)
        assert updated is not None
        return await _start_reply(
            request, store, updated, user, ep, model, user_message=user, title_from=title_from
        )


@router.post("/chats/{chat_id}/regenerate")
async def regenerate(request: Request, chat_id: str, body: Regenerate) -> StreamingResponse:
    """Write a new reply as a sibling of `message_id` (or to it, for a user message)."""
    body.new_id = body.new_id or new_id()
    async with _claim_for(request, chat_id, body.new_id):
        store, chat = await _find(request, chat_id)
        await _check_new(request, store, chat_id, body.new_id)
        await _finish_undo(request, store, chat_id)
        target = await store.message(chat_id, body.message_id)
        if target is None:
            raise HTTPException(404, "Message not found")
        parent = target
        if target.role == "assistant":
            parent = await store.message(chat_id, target.parent_id) if target.parent_id else None
        if parent is None or parent.role != "user":
            raise HTTPException(422, "Only replies to a user message can be regenerated")
        ep, model = await _endpoint_and_model(request, chat, body.endpoint_id, body.model)
        fields = {} if body.once else {"endpoint_id": ep.id, "model_id": model}
        updated = await store.update(chat_id, touch=True, **fields)
        assert updated is not None
        await _check_new(request, store, chat_id, body.new_id)  # preparing took a while
        return await _start_reply(request, store, updated, parent, ep, model, reply_id=body.new_id)


class StopIn(BaseModel):
    # The reply to stop, or what was sent for it (`new_id`): the request may come late, when
    # another one is being written, or before the reply is.
    message_id: str


@router.post("/chats/{chat_id}/stop")
async def stop(request: Request, chat_id: str, body: StopIn | None = None) -> dict[str, bool]:
    """Stop the reply. `stopped`: it is saved and nothing of it runs any more. `stopping`: a change
    it was making is still being finished; the reply's stream ends when that is done. Neither: it
    isn't being written (any more)."""
    gens = _gens(request)
    stopped = await gens.stop(chat_id, message_id=body.message_id if body else None)
    if body and (stopped is None or gens.preparing(chat_id, body.message_id)):
        # What isn't there yet won't begin, however often it is sent. It may have, while that was
        # looked up.
        await _never_begin(request, chat_id, body.message_id)
        stopped = await gens.stop(chat_id, message_id=body.message_id)
    else:
        await _find(request, chat_id)
    return {"stopped": stopped is True, "stopping": stopped is False}


async def _never_begin(request: Request, chat_id: str, message_id: str) -> None:
    store, _ = await _find(request, chat_id)
    await store.withdraw(chat_id, message_id)


async def _withdraw(request: Request, chat_id: str, message_id: str) -> str:
    store, _ = await _find(request, chat_id)
    gens = _gens(request)
    if gens.preparing(chat_id, message_id):
        return "preparing"
    # The store decides, if the request comes in just now: it is added or withdrawn, never both.
    if await store.withdraw(chat_id, message_id):
        return "withdrawn"
    return "preparing" if gens.preparing(chat_id, message_id) else "here"


class WithdrawIn(BaseModel):
    # The `new_id` something was sent with.
    message_id: str


@router.post("/chats/{chat_id}/withdraw")
async def withdraw(request: Request, chat_id: str, body: WithdrawIn) -> dict[str, str]:
    """For a client that got no answer to what it sent: `here` if it was taken, `preparing` if that
    isn't decided yet, else `withdrawn`: it wasn't, and won't be if it still comes."""
    return {"state": await _withdraw(request, chat_id, body.message_id)}


@router.get("/chats/{chat_id}/messages/{message_id}/run")
async def run_log(request: Request, chat_id: str, message_id: str) -> dict[str, Any]:
    """What a reply did and when (lifecycle.py), for finding out why something went wrong: its
    phases, requests to the model and tool calls, without any content."""
    store, _ = await _find(request, chat_id)
    message = await store.message(chat_id, message_id)
    if message is None:
        raise HTTPException(404, "Message not found")
    gen = _gens(request).get(chat_id)
    running = gen if gen is not None and gen.message_id == message_id else None
    saved = _message_json(message, running)
    return {
        "phase": running.run.phase if running else None,
        "status": (saved["stats"] or {}).get("status"),
        "rounds": [
            [
                {k: c.get(k) for k in ("id", "name", "status", "duration_ms")}
                for c in r.get("calls") or []
            ]
            for r in saved["tool_calls"] or []
        ],
        "events": [
            {"at": at, "event": event, **data}
            for at, event, data in await store.events(chat_id, message_id)
        ],
    }


class BookmarkIn(BaseModel):
    on: bool


@router.post("/chats/{chat_id}/messages/{message_id}/bookmark", status_code=204)
async def bookmark(request: Request, chat_id: str, message_id: str, body: BookmarkIn) -> Response:
    """Mark one of the user's messages in the chat's navigation rail, or unmark it."""
    store, _ = await _find(request, chat_id)
    if not await store.bookmark(chat_id, message_id, body.on):
        raise HTTPException(404, "Message not found")
    return Response(status_code=204)


@router.get("/chats/{chat_id}/prompt")
async def get_prompt(request: Request, chat_id: str) -> dict[str, Any]:
    """The chat's latest request to the model, as it was sent (last_prompt.py), and about how many
    `tokens` its parts have. `prompt` is null if none was kept."""
    store, chat = await _find(request, chat_id)
    files = _chats(request).files
    if files is None or chat.temporary:
        return {"prompt": None}
    prompt = await asyncio.to_thread(last_prompt.load, files.folder(chat.id))
    if prompt is None:
        return {"prompt": None}
    path = await history_for(store, chat.id, prompt.get("message_id") or "")
    _, ratio = from_stats([m.stats or {} for m in path])
    return {"prompt": {**prompt, "tokens": last_prompt.tokens(prompt["request"], ratio)}}


ANSWERED = "This call has been answered already"


@router.post("/chats/{chat_id}/tool-approval")
async def tool_approval(request: Request, chat_id: str, body: ToolApproval) -> dict[str, Any]:
    """Run or skip a tool call that is waiting for approval, or answer the model's question. With
    `always`, the answer has the chat's settings as they are then."""
    store, chat = await _find(request, chat_id)
    gen = _gens(request).get(chat_id)
    if gen and body.message_id != gen.message_id:
        raise HTTPException(404, "That reply isn't being written any more")
    tool = gen.approvals.tool_of(body.call_id) if gen else None
    if gen is None or tool is None:
        raise HTTPException(404, "No tool call is waiting for approval")
    if body.approval_id != gen.approvals.id_of(body.call_id):
        raise HTTPException(409, "What this call would do has changed: look at it again")
    if gen.approvals.is_held(body.call_id):
        raise HTTPException(409, ANSWERED)
    if tool == question.TOOL.name:
        text = (body.answer or "").strip()
        if body.approve and not text:
            raise HTTPException(422, "The answer is empty")
        gen.approvals.answer(body.call_id, body.approve, text=text)
        return {"ok": True, "tool": tool}
    always = body.always and not gen.approvals.always_asks(body.call_id)
    text = SETTLED if body.settled else None
    if not (body.approve and always):
        # No await since the checks above, so nothing else can have answered it.
        gen.approvals.answer(body.call_id, body.approve, text=text)
        return {"ok": True, "tool": tool}
    gens, approvals = _gens(request), gen.approvals

    async def allow_always() -> dict[str, Any]:
        async with gens.permissions(chat_id):
            before = (await store.get(chat_id) or chat).allow_tools
            # Answered, or the reply stopped, before this got its turn: then nothing is allowed.
            if body.approval_id != approvals.id_of(body.call_id):
                raise HTTPException(409, ANSWERED)
            if (body.always_id or body.approval_id) != approvals.always_id_of(body.call_id):
                raise HTTPException(409, "This tool was set to ask again since: answer once more")
            allowed = [*(t for t in before if bare(t) != tool), tool]
            try:
                with approvals.hold(body.call_id):
                    saved = await gens.permit(
                        chat_id,
                        before,
                        allowed,
                        lambda: store.update(chat_id, allow_tools=allowed),
                    )
            except sqlite3.Error:
                log.exception("Saving a chat's permission failed")
                raise HTTPException(
                    NOT_SAVED,
                    "The permission couldn't be saved, so the call still waits for your answer",
                ) from None
            # If the reply was stopped while that was saved, the call is over, but the permission
            # holds: that is what the user is told.
            if body.approval_id == approvals.id_of(body.call_id):
                approvals.answer(body.call_id, True, always=True, text=text)
            return {"chat": _settings_json(request, saved)} if saved else {}

    # To the end, also if the request is given up: what is saved is what the reply goes by.
    return {"ok": True, "tool": tool, **await asyncio.shield(allow_always())}


# --- undo a reply's file changes (checkpoints.py) ---------------------------------------


class UndoIn(BaseModel):
    # The `token` of the plan the user was shown: only that is done, to the files as they were.
    token: str
    # Save files that someone else changed too beside themselves first, as they are now.
    keep: bool = False


def _undone(messages: list[Message]) -> set[str]:
    return {m.id for m in messages if "undone" in (m.stats or {})}


async def _undo_plan(
    request: Request, chat_id: str, message_id: str
) -> tuple[Store, Chat, checkpoints.UndoPlan]:
    store, chat = await _find(request, chat_id)
    files = _chats(request).files
    if files is None or chat.temporary:
        raise HTTPException(404, "This chat keeps no copies of files")
    if _gens(request).get(chat_id) is not None:
        raise HTTPException(409, "Wait for the reply to finish, or stop it, first")
    messages = await store.messages(chat_id)  # oldest first
    ids = [m.id for m in messages]
    if message_id not in ids:
        raise HTTPException(404, "Message not found")
    older = set(ids[: ids.index(message_id)])
    undone = _undone(messages)
    folder = files.folder(chat_id)
    try:
        await asyncio.to_thread(checkpoints.sweep, folder, undone)
        plan = await asyncio.to_thread(checkpoints.plan_undo, folder, message_id, older, undone)
    except checkpoints.CheckpointError as exc:
        raise HTTPException(409, str(exc)) from None
    if plan is None:
        raise HTTPException(
            404,
            "There's nothing to undo: this reply kept no copies of the files it changed "
            "(replies from before undo existed keep none, and a fork's are in the first chat)",
        )
    return store, chat, plan


async def _undo_json(store: Store, chat_id: str, plan: checkpoints.UndoPlan) -> dict[str, Any]:
    replies = []
    for rid in plan.replies:
        m = await store.message(chat_id, rid)
        parent = await store.message(chat_id, m.parent_id) if m and m.parent_id else None
        prompt = " ".join((parent.text() if parent else "").split())
        replies.append(
            {
                "id": rid,
                "prompt": prompt[:120] + ("…" if len(prompt) > 120 else ""),
                "created_at": m.created_at if m else None,
            }
        )
    return {
        "replies": replies,
        "files": [f.to_json() for f in plan.files],
        "token": plan.token(),
    }


@router.get("/chats/{chat_id}/messages/{message_id}/undo")
async def undo_plan(request: Request, chat_id: str, message_id: str) -> dict[str, Any]:
    """What undoing this reply's file changes would do: the replies it takes back (this one
    and later ones that changed the same files) and each file's fate."""
    store, _ = await _find(request, chat_id)
    await _try_finish_undo(request, store, chat_id)
    store, _, plan = await _undo_plan(request, chat_id, message_id)
    return await _undo_json(store, chat_id, plan)


@router.post("/chats/{chat_id}/messages/{message_id}/undo")
async def undo(request: Request, chat_id: str, message_id: str, body: UndoIn) -> dict[str, Any]:
    """Put the files back as they were before this reply, undoing later replies too. Only what
    the user was shown (`token`): 409 if any of the files has changed since then."""
    with _claim(request, chat_id):
        if _gens(request).is_forking(chat_id):
            raise HTTPException(409, "This chat is being forked: try again after that")
        store, _ = await _find(request, chat_id)
        await _finish_undo(request, store, chat_id)
        _, _, plan = await _undo_plan(request, chat_id, message_id)
        # Another chat may be at work in the same folder.
        folders = {f.path.parent for f in plan.files}
        if any(workspace.busy(d) for d in folders):
            raise HTTPException(409, "Something is running in this folder: try again after that")
        async with contextlib.AsyncExitStack() as held:
            # All folders before any file, as the tools do it: else two could wait for each other.
            for d in folders:
                await held.enter_async_context(workspace.claim(d, alone=False))
            for f in sorted(plan.files, key=lambda f: str(f.path).lower()):
                await held.enter_async_context(lock(f.path))
            # Nothing of the app can change the files now, so what this finds is what gets undone.
            store, _, plan = await _undo_plan(request, chat_id, message_id)
            if plan.token() != body.token:
                raise HTTPException(409, "The files have changed since you were asked: look again")
            result, journal = await settled(lambda _: checkpoints.undo(plan, body.keep, now()))
        try:
            back = await _note_undo(request, store, chat_id, journal)
        except (OSError, sqlite3.Error) as exc:
            log.warning("Noting an undo in chat %s: %s", chat_id, exc)
            said = "; ".join(result.failed)
            raise HTTPException(
                500,
                (f"Couldn't put back {said}. " if said else "The files are back as they were. ")
                + "But the chat couldn't be given a note of it. That is made up for when you open "
                "the chat again or write in it.",
            ) from exc
        if result.failed:
            # The copies are kept, so undo can be tried again.
            why = "Couldn't put back " + "; ".join(result.failed) + ". "
            kept = f" Copies were kept: {', '.join(result.kept)}." if result.kept else ""
            if journal["outcome"] == checkpoints.NOTHING:
                raise HTTPException(
                    409 if result.conflict else 500, f"{why}No file was changed.{kept}"
                )
            for said, names in (
                ("Only these were undone", list(dict.fromkeys([*back, *result.left]))),
                ("Changed by something else meanwhile, and left like that", result.changed),
                ("Not known how they are now", result.unknown),
                ("Damaged, as writing them failed half way", result.damaged),
                ("What was in them before is in", result.saved),
            ):
                why += f"{said}: {', '.join(names)}. " if names else ""
            raise HTTPException(
                500, f"{why}The others are as they were. Undo again for them.{kept}"
            )
        return {"undone": plan.replies, **await _undo_json(store, chat_id, plan)}


async def _note_undo(
    request: Request, store: Store, chat_id: str, journal: dict[str, Any]
) -> list[str]:
    """Give the chat its note of an undo, all of it or nothing, and end the undo with that. The
    replies are undone; or if only some files are back, it is noted with them how the files are now,
    so that the model knows. So it is with replies an undo has failed for before. Returns the files
    that are back as they were, of the first reply."""
    files = _chats(request).files
    assert files is not None
    folder, at, replies = files.folder(chat_id), journal["at"], journal["replies"]
    done = journal["outcome"] == checkpoints.DONE
    noted = replies if journal["outcome"] == checkpoints.PARTLY else {}
    messages = await store.messages(chat_id)
    state = await asyncio.to_thread(checkpoints.how_files_are, folder, _undone(messages))
    changed = []
    for m in messages:
        stats = dict(m.stats or {})
        old = stats.pop("undone_part", None)
        if done and m.id in replies:
            m.stats = {**stats, "undone": {"at": at, "files": replies[m.id]}}
            changed.append(m)
            continue
        if "undone" in stats or m.id not in state or not (old or m.id in noted):
            continue
        back, others = state[m.id]
        hurt = {*journal["damaged"], *((old or {}).get("damaged") or [])} & set(others)
        part = {
            "files": back,
            "others": [f for f in others if f not in hurt],
            "damaged": sorted(hurt),
        }
        if old and all((old.get(k) or []) == v for k, v in part.items()):
            continue
        if back or others:
            stats["undone_part"] = {"at": at, **part}
        m.stats = stats
        changed.append(m)
    await store.save_messages(changed)
    await asyncio.to_thread(checkpoints.forget, folder, journal)
    first = next(iter(noted), None)
    return state[first][0] if first in state else []


async def _finish_undo(request: Request, store: Store, chat_id: str) -> None:
    """If the chat has no note of its last undo (saving it failed, or the app ended), make up for
    it. For whoever has claimed the chat, before anything builds on what its replies did."""
    files = _chats(request).files
    if files is None:
        return
    try:
        journal = await asyncio.to_thread(checkpoints.unfinished, files.folder(chat_id))
        if journal is not None:
            await _note_undo(request, store, chat_id, journal)
    except (OSError, sqlite3.Error) as exc:
        log.warning("Finishing an undo in chat %s: %s", chat_id, exc)
        raise HTTPException(
            500, "The last undo in this chat couldn't be noted yet. Try again in a moment"
        ) from exc


async def _undo_unnoted(request: Request, chat_id: str) -> bool:
    """Whether the chat may still have to be given a note of its last undo."""
    files = _chats(request).files
    return files is not None and await asyncio.to_thread(
        (files.folder(chat_id) / checkpoints.FOLDER / checkpoints.JOURNAL).exists
    )


async def _try_finish_undo(request: Request, store: Store, chat_id: str) -> None:
    """The same for those who only read the chat: not if it is in use, and it may fail."""
    if not await _undo_unnoted(request, chat_id):
        return
    with contextlib.suppress(HTTPException), _claim(request, chat_id):
        await _finish_undo(request, store, chat_id)


@router.get("/chats/{chat_id}/stream", response_model=None)
async def attach(
    request: Request, chat_id: str, message_id: str | None = None
) -> StreamingResponse | Response:
    """Re-attach to a reply that is still being written (after a reload), only to `message_id` if
    given. 204 if it is over."""
    await _find(request, chat_id)
    gen = _gens(request).get(chat_id)
    if gen is None or message_id not in (None, gen.message_id):
        return Response(status_code=204)
    return _stream(gen)
