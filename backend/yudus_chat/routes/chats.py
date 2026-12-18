"""`/api/chats`: saved and temporary chats, their message trees, and streamed replies."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from .. import endpoint_store, settings_store
from ..chat_store import Chat, Chats, Message, new_id, now
from ..generation import (
    Generation,
    Generations,
    Store,
    history_for,
    new_reply,
    provisional_title,
    run_reply,
)

router = APIRouter()

SSE_HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}


class ChatCreate(BaseModel):
    temporary: bool = False
    title: str | None = Field(default=None, max_length=200)
    endpoint_id: str | None = None
    model_id: str | None = None
    system_prompt: str | None = None
    params: dict[str, Any] | None = None
    # Tool name → on/off for this chat; tools not listed use their default.
    tools: dict[str, bool] | None = None


class ChatPatch(BaseModel):
    title: str | None = Field(default=None, max_length=200)
    endpoint_id: str | None = None
    model_id: str | None = None
    # null resets to the app default.
    system_prompt: str | None = None
    params: dict[str, Any] | None = None
    # Tool name → on/off; null resets every tool to its default.
    tools: dict[str, bool] | None = None
    # Tools that run without asking in this chat; null clears the list.
    allow_tools: list[str] | None = Field(default=None, max_length=1000)
    active_leaf_id: str | None = None


class SendMessage(BaseModel):
    content: str = Field(min_length=1)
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


class ToolApproval(BaseModel):
    call_id: str
    approve: bool
    # Also run this tool without asking for the rest of the chat.
    always: bool = False


class DeleteMany(BaseModel):
    ids: list[str] = Field(max_length=10_000)


class DeleteAll(BaseModel):
    confirm: Literal["delete all"]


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
    """Saved chats, most recently active first. `q` matches titles and message text."""
    return [c.summary() for c in await _chats(request).saved.list(q)]


@router.post("/chats", status_code=201)
async def create_chat(request: Request, body: ChatCreate) -> dict[str, Any]:
    fields = body.model_dump(exclude={"temporary"}, exclude_none=True)
    chat = await _chats(request).create(temporary=body.temporary, **fields)
    return {**chat.to_json(), "messages": [], "generating": False}


@router.get("/chats/{chat_id}")
async def get_chat(request: Request, chat_id: str) -> dict[str, Any]:
    store, chat = await _find(request, chat_id)
    return await _chat_json(request, store, chat)


@router.patch("/chats/{chat_id}")
async def update_chat(request: Request, chat_id: str, body: ChatPatch) -> dict[str, Any]:
    store, _ = await _find(request, chat_id)
    fields = body.model_dump(exclude_unset=True)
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
    if "params" in fields and fields["params"] is None:
        fields["params"] = {}
    if "allow_tools" in fields:
        fields["allow_tools"] = list(dict.fromkeys(fields["allow_tools"] or []))
        gen = _gens(request).get(chat_id)
        if gen is not None:
            gen.approvals.allowed = set(fields["allow_tools"])
    for k in ("endpoint_id", "model_id"):
        if k in fields and fields[k] is None:
            del fields[k]
    chat = await store.update(chat_id, **fields)
    assert chat is not None
    return chat.to_json()


@router.delete("/chats/{chat_id}", status_code=204)
async def delete_chat(request: Request, chat_id: str) -> Response:
    await _find(request, chat_id)
    await _gens(request).stop(chat_id)
    await _chats(request).delete([chat_id])
    return Response(status_code=204)


@router.post("/chats/delete")
async def delete_chats(request: Request, body: DeleteMany) -> dict[str, Any]:
    ids = list(dict.fromkeys(body.ids))
    for chat_id in ids:
        await _gens(request).stop(chat_id)
    return {"deleted": await _chats(request).delete(ids)}


@router.delete("/chats")
async def delete_all_chats(request: Request, body: DeleteAll) -> dict[str, Any]:
    chats = _chats(request)
    for c in await chats.saved.list():
        await _gens(request).stop(c.id)
    return {"deleted": await chats.saved.delete_all()}


@router.post("/chats/{chat_id}/keep")
async def keep_chat(request: Request, chat_id: str) -> dict[str, Any]:
    """Turn a temporary chat into a saved one."""
    _, chat = await _find(request, chat_id)
    if not chat.temporary:
        return chat.to_json()
    if _gens(request).get(chat_id):
        raise HTTPException(409, "Wait for the reply to finish first")
    kept = await _chats(request).keep(chat_id)
    if kept is None:
        raise HTTPException(404, "Chat not found")
    return kept.to_json()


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
    reply = new_reply(chat.id, parent.id, model)
    await store.add_message(reply)
    history = await history_for(store, chat.id, parent.id)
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

    settings = await settings_store.get_all(request.app.state.db)
    tools = request.app.state.tools.enabled(settings, chat.tools)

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
        )

    return _stream(_gens(request).start(gen, run))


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

    user = Message(
        id=new_id(),
        chat_id=chat_id,
        parent_id=parent_id,
        role="user",
        content=body.content,
        created_at=now(),
    )
    await store.add_message(user)

    fields: dict[str, Any] = {"endpoint_id": ep.id, "model_id": model}
    title_from = None
    if not chat.title:
        # Shown right away; the model's own title replaces it once the first reply is done.
        fields["title"] = provisional_title(body.content)
        if parent_id is None and not chat.temporary:
            title_from = body.content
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
    updated = await store.update(chat_id, touch=True, endpoint_id=ep.id, model_id=model)
    assert updated is not None
    return await _start_reply(request, store, updated, parent, ep, model)


@router.post("/chats/{chat_id}/stop")
async def stop(request: Request, chat_id: str) -> dict[str, bool]:
    await _find(request, chat_id)
    return {"stopped": await _gens(request).stop(chat_id)}


@router.post("/chats/{chat_id}/tool-approval")
async def tool_approval(request: Request, chat_id: str, body: ToolApproval) -> dict[str, Any]:
    """Run or skip a tool call that is waiting for approval."""
    store, chat = await _find(request, chat_id)
    gen = _gens(request).get(chat_id)
    tool = gen.approvals.tool_of(body.call_id) if gen else None
    if gen is None or tool is None:
        raise HTTPException(404, "No tool call is waiting for approval")
    if body.approve and body.always and tool not in chat.allow_tools:
        await store.update(chat_id, allow_tools=[*chat.allow_tools, tool])
    gen.approvals.answer(body.call_id, body.approve, body.always)
    return {"ok": True, "tool": tool}


@router.get("/chats/{chat_id}/stream", response_model=None)
async def attach(request: Request, chat_id: str) -> StreamingResponse | Response:
    """Re-attach to a reply that is still being written (after a reload). 204 if none."""
    await _find(request, chat_id)
    gen = _gens(request).get(chat_id)
    return _stream(gen) if gen else Response(status_code=204)
