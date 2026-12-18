"""Running replies.

A reply runs as a background task, not inside the HTTP request: closing or reloading the tab
doesn't stop it, and a reloaded tab can attach to it again (`GET /chats/{id}/stream`), getting
every event from the start. `POST /chats/{id}/stop` cancels it; the partial reply is saved.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import date
from typing import Any

import httpx

from .chat_store import Chat, MemoryChats, Message, SqliteChats, new_id, now, path_to
from .endpoint_store import Endpoint
from .llm.client import UpstreamError, complete, stream_chat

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

Store = SqliteChats | MemoryChats


def sse(event: str, data: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


# --- request body ----------------------------------------------------------------------


def effective_params(defaults: dict[str, Any], chat: dict[str, Any]) -> dict[str, Any]:
    merged = {**(defaults or {}), **(chat or {})}
    return {k: v for k, v in merged.items() if k in SAMPLING_KEYS and v is not None}


def build_messages(system_prompt: str | None, history: list[Message]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if system_prompt and system_prompt.strip():
        out.append(
            {"role": "system", "content": system_prompt.replace("{date}", date.today().isoformat())}
        )
    for m in history:
        if m.role == "assistant":
            # Failed or empty replies aren't part of the conversation the model sees.
            if (m.stats or {}).get("status") == "error" or not m.text().strip():
                continue
            out.append({"role": "assistant", "content": m.text()})
        elif m.role == "user":
            out.append({"role": "user", "content": m.content})
    return out


def build_body(
    chat: Chat, settings: dict[str, Any], model: str, history: list[Message]
) -> dict[str, Any]:
    system = chat.system_prompt if chat.system_prompt is not None else settings["system_prompt"]
    body: dict[str, Any] = {"model": model, "messages": build_messages(system, history)}
    body.update(effective_params(settings["params"], chat.params))
    return body


# --- titles ----------------------------------------------------------------------------

TITLE_MAX = 60
QUOTES = "\"'\u201c\u201d\u2018\u2019\u00ab\u00bb"

TITLE_SYSTEM = (
    "You name chat conversations. Reply with a short title of 2 to 6 words that says what the "
    "conversation is about, in the language of the conversation. No quotes, no punctuation at "
    "the end, no preamble."
)


def provisional_title(text: str) -> str:
    """The first line of the first message, cut at a word boundary."""
    line = next((ln.strip() for ln in text.splitlines() if ln.strip()), "")
    line = re.sub(r"\s+", " ", line)
    if len(line) <= 48:
        return line or "New chat"
    cut = line[:48].rsplit(" ", 1)[0]
    return (cut if len(cut) > 20 else line[:48]).rstrip(" ,.;:") + "…"


def clean_title(raw: str) -> str:
    line = next((ln.strip() for ln in raw.splitlines() if ln.strip()), "")
    line = re.sub(r"^(title|chat title)\s*:\s*", "", line, flags=re.IGNORECASE)
    line = re.sub(r"[*_#`]", "", line).strip().strip(QUOTES).strip()
    line = line.rstrip(".!:;,").strip()
    return line[:TITLE_MAX].strip()


async def write_title(
    http: httpx.AsyncClient, ep: Endpoint, model: str, question: str, answer: str
) -> str:
    """Ask the model for a short title. Returns "" if it couldn't."""
    prompt = (
        f"Conversation:\n\nUser: {question[:1500]}\n\nAssistant: {answer[:800]}\n\nWrite the title."
    )
    body: dict[str, Any] = {
        "model": model,
        "messages": [
            {"role": "system", "content": TITLE_SYSTEM},
            {"role": "user", "content": prompt},
        ],
        "max_tokens": 40,
        "temperature": 0.3,
        # Thinking models would spend the whole budget thinking. Servers that don't know this
        # field ignore it; strict ones reject it, so retry without.
        "chat_template_kwargs": {"enable_thinking": False},
    }
    try:
        try:
            raw = await complete(http, ep, body)
        except UpstreamError as exc:
            if not str(exc).startswith(("HTTP 400", "HTTP 422")):
                raise
            body.pop("chat_template_kwargs")
            raw = await complete(http, ep, body)
    except UpstreamError as exc:
        log.info("title generation failed: %s", exc)
        return ""
    return clean_title(raw)


# --- running replies -------------------------------------------------------------------


class Generation:
    """One running reply. Keeps every event so late subscribers get the whole stream."""

    def __init__(self, chat_id: str, message_id: str) -> None:
        self.chat_id = chat_id
        self.message_id = message_id
        self.events: list[str] = []
        self.finished = False
        self.task: asyncio.Task[None] | None = None
        self._cond = asyncio.Condition()

    async def emit(self, event: str, data: dict[str, Any]) -> None:
        async with self._cond:
            self.events.append(sse(event, data))
            self._cond.notify_all()

    async def close(self) -> None:
        async with self._cond:
            self.finished = True
            self._cond.notify_all()

    async def subscribe(self) -> AsyncIterator[str]:
        i = 0
        while True:
            async with self._cond:
                while i >= len(self.events) and not self.finished:
                    await self._cond.wait()
                batch = self.events[i:]
                i = len(self.events)
                finished = self.finished
            for e in batch:
                yield e
            if finished and i >= len(self.events):
                return


class Generations:
    """Running replies by chat id. At most one per chat."""

    def __init__(self) -> None:
        self._running: dict[str, Generation] = {}

    def get(self, chat_id: str) -> Generation | None:
        return self._running.get(chat_id)

    def start(self, gen: Generation, run: Callable[[Generation], Awaitable[None]]) -> Generation:
        self._running[gen.chat_id] = gen

        async def wrapper() -> None:
            try:
                await run(gen)
            finally:
                await gen.close()
                if self._running.get(gen.chat_id) is gen:
                    del self._running[gen.chat_id]

        gen.task = asyncio.create_task(wrapper())
        return gen

    async def stop(self, chat_id: str, wait: float = 5.0) -> bool:
        gen = self._running.get(chat_id)
        if gen is None or gen.task is None:
            return False
        gen.task.cancel()
        with contextlib.suppress(Exception):
            await asyncio.wait({gen.task}, timeout=wait)
        return True

    async def stop_all(self) -> None:
        for chat_id in list(self._running):
            await self.stop(chat_id, wait=2.0)


async def run_reply(
    gen: Generation,
    *,
    store: Store,
    chat: Chat,
    reply: Message,
    history: list[Message],
    ep: Endpoint,
    model: str,
    http: httpx.AsyncClient,
    settings: dict[str, Any],
    title_from: str | None,
) -> None:
    """Stream one reply into `reply` (already stored, empty) and save it when it ends.

    `title_from` is the first user message when this reply should also name the chat.
    """
    body = build_body(chat, settings, model, history)
    content: list[str] = []
    reasoning: list[str] = []
    stats: dict[str, Any] = {}
    started = time.perf_counter()
    think_started: float | None = None
    think_ms: int | None = None
    finish_reason = "stop"
    status = "done"
    error: str | None = None

    async def save() -> None:
        reply.content = "".join(content)
        reply.reasoning = "".join(reasoning) or None
        reply.stats = {
            **stats,
            "status": status,
            "finish_reason": finish_reason,
            "think_ms": think_ms,
            "duration_ms": round((time.perf_counter() - started) * 1000),
            **({"error": error} if error else {}),
        }
        await store.save_message(reply)

    try:
        async for event, data in stream_chat(http, ep, body):
            if event == "reasoning_delta":
                if think_started is None:
                    think_started = time.perf_counter()
                reasoning.append(data["text"])
            elif event == "content_delta":
                if think_started is not None and think_ms is None:
                    think_ms = round((time.perf_counter() - think_started) * 1000)
                content.append(data["text"])
            elif event == "usage":
                stats.update({k: v for k, v in data.items() if v is not None})
            elif event == "done":
                finish_reason = data.get("finish_reason") or "stop"
                continue  # sent after saving, below
            await gen.emit(event, data)
    except asyncio.CancelledError:
        status, finish_reason = "stopped", "cancelled"
    except UpstreamError as exc:
        status, error = "error", str(exc)
    except Exception:
        log.exception("reply failed")
        status, error = "error", "Internal error while streaming the reply"

    if think_started is not None and think_ms is None:
        think_ms = round((time.perf_counter() - think_started) * 1000)
    # Saving must finish even if a second cancel arrives.
    await asyncio.shield(save())
    if status == "error":
        await gen.emit("error", {"message": error})
    else:
        # think_ms: the server's own measure, right even for a tab that attached late.
        await gen.emit("done", {"finish_reason": finish_reason, "think_ms": think_ms})

    if title_from is not None and status == "done" and settings.get("auto_title", True):
        title = await write_title(http, ep, model, title_from, "".join(content))
        current = await store.get(chat.id)
        # Only if the user hasn't renamed the chat in the meantime.
        if title and current and current.title == chat.title:
            await store.update(chat.id, title=title)
            await gen.emit("title", {"chat_id": chat.id, "title": title})


def new_reply(chat_id: str, parent_id: str, model: str) -> Message:
    return Message(
        id=new_id(),
        chat_id=chat_id,
        parent_id=parent_id,
        role="assistant",
        content="",
        created_at=now(),
        model_id=model,
        stats={"status": "streaming"},
    )


async def history_for(store: Store, chat_id: str, leaf_id: str) -> list[Message]:
    return path_to(await store.messages(chat_id), leaf_id)
