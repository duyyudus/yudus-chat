"""Streaming `/chat/completions`: turns OpenAI chunks into the app's own SSE events."""

from __future__ import annotations

import json
import time
from collections.abc import AsyncIterator
from typing import Any

import httpx

from ..endpoint_store import Endpoint
from .discovery import api_base, auth_headers, describe_error
from .reasoning import ThinkSplitter

# Read timeout is per chunk; a long prompt can take a while before the first token.
CHAT_TIMEOUT = httpx.Timeout(10.0, read=600.0)

Event = tuple[str, dict[str, Any]]


class UpstreamError(Exception):
    """The LLM server failed; the message is safe to show to the user."""


def error_message(body: str) -> str:
    """Best-effort message from an error response body (OpenAI, llama.cpp, FastAPI shapes)."""
    try:
        data = json.loads(body)
    except ValueError:
        return body.strip()[:500] or "no details"
    if isinstance(data, dict):
        err = data.get("error", data.get("detail"))
        if isinstance(err, dict) and err.get("message"):
            return str(err["message"])
        if isinstance(err, str):
            return err
    return body.strip()[:500]


class _Turn:
    """Accumulates one streamed completion into events."""

    def __init__(self) -> None:
        self.splitter = ThinkSplitter()
        self.finish_reason: str | None = None
        self.usage: dict[str, Any] | None = None
        self.timings: dict[str, Any] | None = None
        self.started = time.perf_counter()
        self.first_token: float | None = None

    def chunk(self, chunk: dict[str, Any]) -> list[Event]:
        if chunk.get("error"):
            raise UpstreamError(error_message(json.dumps(chunk)))
        if isinstance(chunk.get("usage"), dict):
            self.usage = chunk["usage"]
        if isinstance(chunk.get("timings"), dict):
            self.timings = chunk["timings"]
        events: list[Event] = []
        for choice in chunk.get("choices") or []:
            delta = choice.get("delta") or choice.get("message") or {}
            reasoning = delta.get("reasoning_content") or delta.get("reasoning")
            if isinstance(reasoning, str) and reasoning:
                self._mark_first()
                events.append(("reasoning_delta", {"text": reasoning}))
            content = delta.get("content")
            if isinstance(content, str) and content:
                self._mark_first()
                events.extend((f"{k}_delta", {"text": t}) for k, t in self.splitter.feed(content))
            if choice.get("finish_reason"):
                self.finish_reason = choice["finish_reason"]
        return events

    def finish(self) -> list[Event]:
        events: list[Event] = [(f"{k}_delta", {"text": t}) for k, t in self.splitter.flush()]
        usage = self.usage or {}
        completion = usage.get("completion_tokens")
        tok_per_s = None
        if self.timings and self.timings.get("predicted_per_second"):
            tok_per_s = float(self.timings["predicted_per_second"])
        elif isinstance(completion, int) and self.first_token is not None:
            elapsed = time.perf_counter() - self.first_token
            tok_per_s = completion / elapsed if elapsed > 0 else None
        if usage or tok_per_s:
            events.append(
                (
                    "usage",
                    {
                        "prompt_tokens": usage.get("prompt_tokens"),
                        "completion_tokens": completion,
                        "tok_per_s": round(tok_per_s, 1) if tok_per_s else None,
                    },
                )
            )
        events.append(("done", {"finish_reason": self.finish_reason or "stop"}))
        return events

    def _mark_first(self) -> None:
        if self.first_token is None:
            self.first_token = time.perf_counter()


async def stream_chat(
    client: httpx.AsyncClient, ep: Endpoint, body: dict[str, Any]
) -> AsyncIterator[Event]:
    """POST a streaming completion and yield `(event, data)` pairs. Raises UpstreamError."""
    body = {**body, "stream": True, "stream_options": {"include_usage": True}}
    url = f"{api_base(ep.base_url)}/chat/completions"
    turn = _Turn()
    try:
        async with client.stream(
            "POST", url, json=body, headers=auth_headers(ep), timeout=CHAT_TIMEOUT
        ) as r:
            if r.status_code >= 400:
                text = (await r.aread()).decode(errors="replace")
                raise UpstreamError(f"HTTP {r.status_code}: {error_message(text)}")
            if r.headers.get("content-type", "").startswith("application/json"):
                # The server ignored `stream: true` and sent the whole completion at once.
                for ev in turn.chunk(json.loads(await r.aread())):
                    yield ev
            else:
                async for line in r.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        break
                    try:
                        chunk = json.loads(data)
                    except ValueError:
                        continue
                    for ev in turn.chunk(chunk):
                        yield ev
    except (httpx.HTTPError, httpx.InvalidURL) as exc:
        raise UpstreamError(describe_error(exc)) from exc
    for ev in turn.finish():
        yield ev


async def complete(
    client: httpx.AsyncClient, ep: Endpoint, body: dict[str, Any], seconds: float = 30.0
) -> str:
    """One non-streamed completion; returns the reply text with any `<think>` part removed."""
    url = f"{api_base(ep.base_url)}/chat/completions"
    try:
        r = await client.post(
            url, json={**body, "stream": False}, headers=auth_headers(ep), timeout=seconds
        )
    except (httpx.HTTPError, httpx.InvalidURL) as exc:
        raise UpstreamError(describe_error(exc)) from exc
    if r.status_code >= 400:
        raise UpstreamError(f"HTTP {r.status_code}: {error_message(r.text)}")
    try:
        content = r.json()["choices"][0]["message"].get("content") or ""
    except (ValueError, KeyError, IndexError, TypeError, AttributeError) as exc:
        raise UpstreamError("Unexpected completion response") from exc
    splitter = ThinkSplitter()
    parts = splitter.feed(str(content)) + splitter.flush()
    return "".join(t for kind, t in parts if kind == "content")
