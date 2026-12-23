"""`/api/chats`: saved and temporary chats, their message trees, and streamed replies."""

from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
from collections import OrderedDict
from typing import Any, Literal
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field

from .. import checkpoints, endpoint_store, model_store, settings_store, side, skills, summary
from ..agent_loop import cancel_calls
from ..browser import find_browser
from ..chat_files import TOOL_IMAGES, image_type
from ..chat_store import Attachment, Chat, Chats, Message, SideOf, new_id, now
from ..documents import MAX_DOCUMENT_BYTES, DocumentError, extract, is_scan, kind_of
from ..generation import (
    THINK_MODES,
    Generation,
    Generations,
    Store,
    history_for,
    new_reply,
    provisional_title,
    run_reply,
)
from ..llm.client import UpstreamError
from ..tools import question
from ..tools import skill as skill_tool
from ..tools.files import _file_locks, _lock_key
from ..work_dir import FolderError, check_folder, folder_of, has_folder
from .endpoints import model_info

router = APIRouter()

SSE_HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}


class SideIn(BaseModel):
    chat_id: str
    message_id: str
    quote: str = Field(min_length=1)


class ChatCreate(BaseModel):
    temporary: bool = False
    # Makes a side chat about a passage of another chat. Always temporary.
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
    # The folder on the computer the chat works in (saved chats only).
    work_dir: str | None = Field(default=None, max_length=4096)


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
    # Tools that run without asking in this chat; null clears the list.
    allow_tools: list[str] | None = Field(default=None, max_length=1000)
    active_leaf_id: str | None = None
    pinned: bool | None = None
    # null or "" goes back to the chat's own workspace.
    work_dir: str | None = Field(default=None, max_length=4096)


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


class Regenerate(BaseModel):
    # An assistant message gets a new sibling; a user message gets a new reply.
    message_id: str
    endpoint_id: str | None = None
    model: str | None = None
    # Use that model for this reply only; the chat keeps its own.
    once: bool = False


class ToolApproval(BaseModel):
    call_id: str
    approve: bool
    # Also run this tool without asking for the rest of the chat.
    always: bool = False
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


def _work_dir(request: Request, path: str) -> str:
    try:
        return check_folder(path, request.app.state.data_dir)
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


def _message_json(m: Message, running: Generation | None) -> dict[str, Any]:
    data = m.to_json()
    stats = m.stats or {}
    if stats.get("status") == "streaming" and (running is None or running.message_id != m.id):
        # The app stopped while this reply was streaming.
        data["stats"] = {**stats, "status": "error", "error": "The reply was interrupted"}
        cancel_calls(data["tool_calls"] or [])
    return data


async def _chat_json(request: Request, store: Store, chat: Chat) -> dict[str, Any]:
    running = _gens(request).get(chat.id)
    messages = await store.messages(chat.id)
    return {
        **chat.to_json(),
        "messages": [_message_json(m, running) for m in messages],
        "generating": running is not None,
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
                "generating": gen is not None and not gen.replied,
                "needs_approval": gen is not None and bool(gen.approvals.pending()),
            }
        )
    return out


@router.post("/chats", status_code=201)
async def create_chat(request: Request, body: ChatCreate) -> dict[str, Any]:
    fields = body.model_dump(exclude={"temporary", "side"}, exclude_none=True)
    if "params" in fields:
        fields["params"] = _check_params(fields["params"])
    if body.work_dir:
        if body.temporary or body.side:
            raise HTTPException(422, "A temporary chat can't work in a folder")
        fields["work_dir"] = _work_dir(request, body.work_dir)
    else:
        fields.pop("work_dir", None)
    if body.side:
        store, main = await _find(request, body.side.chat_id)
        if main.side:
            raise HTTPException(422, "A side chat can't have its own side chat")
        if await store.message(main.id, body.side.message_id) is None:
            raise HTTPException(404, "Message not found")
        # What the user allowed in the chat holds next to it too.
        fields.update(side=SideOf(**body.side.model_dump()), allow_tools=list(main.allow_tools))
    chat = await _chats(request).create(temporary=body.temporary, **fields)
    return {**chat.to_json(), "messages": [], "generating": False}


@router.post("/folders/check")
async def check_work_dir(request: Request, body: FolderIn) -> dict[str, str]:
    """The folder as a chat would store it, or 422 saying why it can't be one."""
    return {"path": _work_dir(request, body.path)}


@router.get("/chats/{chat_id}")
async def get_chat(request: Request, chat_id: str) -> dict[str, Any]:
    store, chat = await _find(request, chat_id)
    return await _chat_json(request, store, chat)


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
            fields["work_dir"] = _work_dir(request, fields["work_dir"])
    if "title" in fields:
        title = (fields["title"] or "").strip()
        if not title:
            raise HTTPException(422, "Title can't be empty")
        fields["title"] = title
    leaf = fields.get("active_leaf_id")
    if leaf is not None and await store.message(chat_id, leaf) is None:
        raise HTTPException(422, "No such message in this chat")
    if fields.get("active_leaf_id", "") is None:
        del fields["active_leaf_id"]
    if "params" in fields:
        fields["params"] = _check_params(fields["params"]) or {}
    if "allow_tools" in fields:
        fields["allow_tools"] = list(dict.fromkeys(fields["allow_tools"] or []))
        gen = _gens(request).get(chat_id)
        if gen is not None:
            gen.approvals.allowed = set(fields["allow_tools"])
    for k in ("endpoint_id", "model_id", "pinned"):
        if k in fields and fields[k] is None:
            del fields[k]
    chat = await store.update(chat_id, **fields)
    assert chat is not None
    return chat.to_json()


async def _stop_all(request: Request, ids: list[str]) -> None:
    """Before deleting chats: stop the replies being written in them and in their side chats,
    and close their browser tabs."""
    for chat_id in [*ids, *_chats(request).temp.sides_of(ids)]:
        await _gens(request).stop(chat_id)
        await request.app.state.browsers.forget(chat_id)


@router.delete("/chats/{chat_id}", status_code=204)
async def delete_chat(request: Request, chat_id: str) -> Response:
    await _find(request, chat_id)
    await _stop_all(request, [chat_id])
    await _chats(request).delete([chat_id])
    return Response(status_code=204)


@router.post("/chats/delete")
async def delete_chats(request: Request, body: DeleteMany) -> dict[str, Any]:
    ids = list(dict.fromkeys(body.ids))
    await _stop_all(request, ids)
    return {"deleted": await _chats(request).delete(ids)}


@router.delete("/chats")
async def delete_all_chats(request: Request, body: DeleteAll) -> dict[str, Any]:
    chats = _chats(request)
    ids = [c.id for c in await chats.saved.list()]
    await _stop_all(request, ids)
    await chats.temp.delete(chats.temp.sides_of(ids))
    return {"deleted": await chats.saved.delete_all()}


@router.post("/chats/{chat_id}/keep")
async def keep_chat(request: Request, chat_id: str) -> dict[str, Any]:
    """Turn a temporary chat into a saved one."""
    _, chat = await _find(request, chat_id)
    if not chat.temporary:
        return chat.to_json()
    if chat.side:
        raise HTTPException(422, "A side chat can't be kept")
    if _gens(request).get(chat_id):
        raise HTTPException(409, "Wait for the reply to finish first")
    kept = await _chats(request).keep(chat_id)
    if kept is None:
        raise HTTPException(404, "Chat not found")
    return kept.to_json()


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
    store, _ = await _find(request, chat_id)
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
) -> StreamingResponse:
    chat_files = _chats(request).files
    work_dir = await asyncio.to_thread(folder_of, chat, chat_files)
    history = await history_for(store, chat.id, parent.id)
    files: dict[str, Attachment] = {}
    if chat.side:
        found = await side.context(_chats(request), chat.side, history)
        if found is None:
            raise HTTPException(404, "The chat this is about no longer exists")
        history, files = found
    reply = new_reply(chat.id, parent.id, model)
    await store.add_message(reply)
    gen = Generation(chat.id, reply.id, chat.allow_tools)
    if user_message is not None:
        await gen.emit("user_message", user_message.to_json())
    start = {
        "message_id": reply.id,
        "parent_id": parent.id,
        "model": model,
        "created_at": reply.created_at,
    }
    await gen.emit("message_start", start)

    db = request.app.state.db
    settings = {
        **await settings_store.get_all(db),
        "search_keys": await settings_store.search_keys(db),
    }
    # The chat's own switches count over the app's, for the prompt and the skill tool alike.
    settings["skills_off"] = sorted(skills.off_in_chat(settings, chat.skills))
    info = await model_info(request, ep, model)
    # A model marked as not handling tools gets none (Settings, Models).
    tools = (
        request.app.state.tools.enabled(settings, chat.tools, folder=has_folder(chat, chat_files))
        if model_store.caps_of(info)["tools"]
        else []
    )
    # The pane shows the main chat's browser, so a side chat has none.
    if chat.side or not await asyncio.to_thread(find_browser):
        tools = [t for t in tools if t.group != "Browser"]

    browser = None
    if any(t.name == "browser_open" for t in tools):
        browser = request.app.state.browsers.of(chat.id, private=chat.temporary)
        browser.use_folder(
            work_dir,
            chat_files.uploads(chat.id) if work_dir and chat_files else None,
            request.app.state.data_dir,
            (request.scope.get("server") or (None, None))[1],
        )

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
            folder=chat_files.folder(chat.id) if chat_files and not chat.temporary else None,
            work_dir=work_dir,
            own_folder=not chat.work_dir and work_dir is not None,
            browser=browser,
        )

    return _stream(_gens(request).start(gen, run))


@router.post("/chats/{chat_id}/summary")
async def summarize_chat(request: Request, chat_id: str) -> dict[str, Any]:
    """A summary of the active branch, to start a new chat from ("Continue in a new chat")."""
    store, chat = await _find(request, chat_id)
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
        )
    except UpstreamError as exc:
        raise HTTPException(502, f"Couldn't write the summary: {exc}") from exc
    return {"summary": text, "title": chat.title}


async def _picked_skill(request: Request, chat: Chat, text: str) -> dict[str, str] | None:
    """The skill a message picks with `/name`, as a part of the message. Only one the chat uses:
    anything else is sent as it was typed."""
    if not text.lstrip().startswith("/"):
        return None
    settings = await settings_store.get_all(request.app.state.db)
    work_dir = await asyncio.to_thread(folder_of, chat, _chats(request).files)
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


@router.post("/chats/{chat_id}/messages")
async def send_message(request: Request, chat_id: str, body: SendMessage) -> StreamingResponse:
    """Add a user message and stream the reply (SSE)."""
    store, chat = await _find(request, chat_id)
    if _gens(request).get(chat_id):
        raise HTTPException(409, "A reply is already being written in this chat")
    ep, model = await _endpoint_and_model(request, chat, body.endpoint_id, body.model)

    parent_id = body.parent_id if "parent_id" in body.model_fields_set else chat.active_leaf_id
    if parent_id is not None and await store.message(chat_id, parent_id) is None:
        raise HTTPException(422, "No such message in this chat")

    if not body.content.strip() and not body.attachments:
        raise HTTPException(422, "Write a message or attach a file")
    content: Any = body.content
    picked = await _picked_skill(request, chat, body.content)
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
        id=new_id(),
        chat_id=chat_id,
        parent_id=parent_id,
        role="user",
        content=content,
        created_at=now(),
    )
    await store.add_message(user)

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
    store, chat = await _find(request, chat_id)
    if _gens(request).get(chat_id):
        raise HTTPException(409, "A reply is already being written in this chat")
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
    return await _start_reply(request, store, updated, parent, ep, model)


@router.post("/chats/{chat_id}/stop")
async def stop(request: Request, chat_id: str) -> dict[str, bool]:
    await _find(request, chat_id)
    return {"stopped": await _gens(request).stop(chat_id)}


@router.post("/chats/{chat_id}/tool-approval")
async def tool_approval(request: Request, chat_id: str, body: ToolApproval) -> dict[str, Any]:
    """Run or skip a tool call that is waiting for approval, or answer the model's question."""
    store, chat = await _find(request, chat_id)
    gen = _gens(request).get(chat_id)
    tool = gen.approvals.tool_of(body.call_id) if gen else None
    if gen is None or tool is None:
        raise HTTPException(404, "No tool call is waiting for approval")
    if tool == question.TOOL.name:
        text = (body.answer or "").strip()
        if body.approve and not text:
            raise HTTPException(422, "The answer is empty")
        gen.approvals.answer(body.call_id, body.approve, text=text)
        return {"ok": True, "tool": tool}
    always = body.always and not gen.approvals.always_asks(body.call_id)
    if body.approve and always and tool not in chat.allow_tools:
        await store.update(chat_id, allow_tools=[*chat.allow_tools, tool])
    gen.approvals.answer(body.call_id, body.approve, always)
    return {"ok": True, "tool": tool}


# --- undo a reply's file changes (checkpoints.py) ---------------------------------------


class UndoIn(BaseModel):
    # The replies the user was shown, so a list that changed meanwhile isn't undone blindly.
    replies: list[str]


async def _undo_plan(
    request: Request, chat_id: str, message_id: str
) -> tuple[Store, Chat, checkpoints.UndoPlan]:
    store, chat = await _find(request, chat_id)
    files = _chats(request).files
    if files is None or chat.temporary:
        raise HTTPException(404, "This chat keeps no copies of files")
    if _gens(request).get(chat_id) is not None:
        raise HTTPException(409, "Wait for the reply to finish, or stop it, first")
    if await store.message(chat_id, message_id) is None:
        raise HTTPException(404, "Message not found")
    plan = await asyncio.to_thread(checkpoints.plan_undo, files.folder(chat_id), message_id)
    if plan is None:
        raise HTTPException(
            404,
            "There's nothing to undo: this reply kept no copies of the files it changed "
            "(replies from before undo existed keep none)",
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
    return {"replies": replies, "files": [f.to_json() for f in plan.files]}


@router.get("/chats/{chat_id}/messages/{message_id}/undo")
async def undo_plan(request: Request, chat_id: str, message_id: str) -> dict[str, Any]:
    """What undoing this reply's file changes would do: the replies it takes back (this one
    and later ones that changed the same files) and each file's fate."""
    store, _, plan = await _undo_plan(request, chat_id, message_id)
    return await _undo_json(store, chat_id, plan)


@router.post("/chats/{chat_id}/messages/{message_id}/undo")
async def undo(request: Request, chat_id: str, message_id: str, body: UndoIn) -> dict[str, Any]:
    """Put the files back as they were before this reply, undoing later replies too."""
    store, _, plan = await _undo_plan(request, chat_id, message_id)
    if body.replies != plan.replies:
        raise HTTPException(409, "Other replies changed these files meanwhile: look again")
    failed: list[str] = []
    for f in plan.files:
        async with _file_locks.setdefault(_lock_key(f.path), asyncio.Lock()):
            try:
                await asyncio.to_thread(checkpoints.undo_file, f)
            except OSError as exc:
                failed.append(f"{f.rel}: {exc.strerror or exc}")
    if failed:
        # The copies are kept, so undo can be tried again.
        raise HTTPException(500, "Couldn't put back " + "; ".join(failed))
    at = now()
    for rid in plan.replies:
        m = await store.message(chat_id, rid)
        if m is None:
            continue
        own = await asyncio.to_thread(_files_of, plan, rid)
        m.stats = {**(m.stats or {}), "undone": {"at": at, "files": own}}
        await store.save_message(m)
    await asyncio.to_thread(checkpoints.forget, plan)
    return {"undone": plan.replies, **await _undo_json(store, chat_id, plan)}


def _files_of(plan: checkpoints.UndoPlan, reply_id: str) -> list[str]:
    """The files one undone reply had changed, as the model knows them."""
    d = next(d for d in plan.dirs if d.name == reply_id)
    data = checkpoints.read_manifest(d)
    return sorted(e["rel"] for e in data["files"].values())


@router.get("/chats/{chat_id}/stream", response_model=None)
async def attach(request: Request, chat_id: str) -> StreamingResponse | Response:
    """Re-attach to a reply that is still being written (after a reload). 204 if none."""
    await _find(request, chat_id)
    gen = _gens(request).get(chat_id)
    return _stream(gen) if gen else Response(status_code=204)
