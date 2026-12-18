"""`POST /api/chat`: stream one reply over SSE.

M1 has no persistence: the frontend sends the whole conversation each time. M2 replaces
this with `/api/chats/{id}/messages`, which keeps the same event stream.
"""

from __future__ import annotations

import json
import logging
import uuid
from collections.abc import AsyncIterator
from datetime import date
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from .. import endpoint_store as store
from ..llm.client import UpstreamError, stream_chat

router = APIRouter()
log = logging.getLogger(__name__)

# Sampling parameters passed through to the server when set.
SAMPLING_KEYS = (
    "temperature",
    "top_p",
    "top_k",
    "min_p",
    "max_tokens",
    "presence_penalty",
    "frequency_penalty",
    "repeat_penalty",
    "seed",
)


class ChatMessage(BaseModel):
    role: Literal["system", "user", "assistant"]
    content: str


class ChatRequest(BaseModel):
    endpoint_id: str
    model: str = Field(min_length=1)
    messages: list[ChatMessage] = Field(min_length=1)
    system_prompt: str | None = None
    params: dict[str, Any] = Field(default_factory=dict)


def build_body(req: ChatRequest) -> dict[str, Any]:
    messages: list[dict[str, Any]] = []
    if req.system_prompt and req.system_prompt.strip():
        prompt = req.system_prompt.replace("{date}", date.today().isoformat())
        messages.append({"role": "system", "content": prompt})
    messages.extend(m.model_dump() for m in req.messages)
    body: dict[str, Any] = {"model": req.model, "messages": messages}
    body.update({k: v for k, v in req.params.items() if k in SAMPLING_KEYS and v is not None})
    return body


def sse(event: str, data: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


@router.post("/chat")
async def chat(request: Request, req: ChatRequest) -> StreamingResponse:
    ep = await store.get(request.app.state.db, req.endpoint_id)
    if ep is None:
        raise HTTPException(404, "Endpoint not found")
    body = build_body(req)
    http = request.app.state.http

    async def events() -> AsyncIterator[str]:
        yield sse("message_start", {"message_id": uuid.uuid4().hex, "model": req.model})
        try:
            async for event, data in stream_chat(http, ep, body):
                yield sse(event, data)
        except UpstreamError as exc:
            yield sse("error", {"message": str(exc)})
        except Exception:
            log.exception("chat stream failed")
            yield sse("error", {"message": "Internal error while streaming the reply"})
        # A client disconnect cancels this generator, which closes the upstream request,
        # so the LLM server stops generating too.

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
