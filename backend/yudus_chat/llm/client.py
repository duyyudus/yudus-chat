"""Streaming `/chat/completions`: turns OpenAI chunks into the app's own SSE events."""

from __future__ import annotations

import asyncio
import json
import re
import secrets
import string
import time
from collections.abc import AsyncIterator
from typing import Any

import httpx

from ..endpoint_store import Endpoint
from .discovery import api_base, auth_headers, describe_error
from .reasoning import ThinkSplitter

# Local servers can be slow to start a reply (loading the model, reading a long prompt), and
# then stream steadily; a server that goes quiet mid-reply has usually hung. So there are two
# limits, in seconds: until the first token, and between chunks after it (settings `timeouts`).
FIRST_TOKEN_TIMEOUT = 600.0
IDLE_TIMEOUT = 180.0
CONNECT_TIMEOUT = 10.0

Event = tuple[str, dict[str, Any]]


class UpstreamError(Exception):
    """The LLM server failed; the message is safe to show to the user."""


class ContextFullError(UpstreamError):
    """The server refused the request because the conversation doesn't fit its context."""

    def __init__(self, message: str, prompt_tokens: int | None = None, n_ctx: int | None = None):
        super().__init__(message)
        self.prompt_tokens = prompt_tokens
        self.n_ctx = n_ctx


# How servers say the prompt is too long: llama.cpp (`exceed_context_size_error`), vLLM and
# OpenAI ("maximum context length", `context_length_exceeded`), LM Studio ("context the
# overflows", "context length of only"). Ollama cuts the prompt itself and says nothing.
CONTEXT_FULL = re.compile(
    r"exceed_context_size|exceeds? the available context|context_length_exceeded"
    r"|maximum context length|context (?:the )?overflows?|context length of only"
    r"|(?:prompt|input) is too long|too many tokens",
    re.IGNORECASE,
)


def context_full_error(body: str) -> ContextFullError | None:
    """A ContextFullError when an error body says the prompt didn't fit, else None."""
    if not CONTEXT_FULL.search(body):
        return None
    prompt = n_ctx = None
    try:
        err = json.loads(body).get("error")
        if isinstance(err, dict):
            prompt, n_ctx = err.get("n_prompt_tokens"), err.get("n_ctx")
    except (ValueError, AttributeError):
        pass
    if not isinstance(prompt, int) or not isinstance(n_ctx, int):
        # vLLM: "maximum context length is 32768 tokens. However, you requested 33000 tokens"
        m = re.search(r"context length is (\d+).*?requested (\d+)", body, re.DOTALL)
        # LM Studio: "keep the first 34000 tokens … context length of only 32768 tokens"
        m2 = re.search(r"first (\d+) tokens.*?context length of only (\d+)", body, re.DOTALL)
        if m:
            n_ctx, prompt = int(m.group(1)), int(m.group(2))
        elif m2:
            prompt, n_ctx = int(m2.group(1)), int(m2.group(2))
        else:
            prompt = n_ctx = None
    size = f" ({prompt:,} tokens; the server allows {n_ctx:,})" if prompt and n_ctx else ""
    return ContextFullError(
        f"This conversation no longer fits in the model's context{size}. Start a new chat, "
        "remove large attachments, or load the model with a larger context.",
        prompt,
        n_ctx,
    )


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


def new_call_id() -> str:
    # 9 alphanumerics: the strictest format servers ask for (Mistral templates).
    return "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(9))


def parse_text_tool_calls(text: str) -> list[dict[str, Any]]:
    """Calls written as `<tool_call>{"name": …, "arguments": {…}}</tool_call>` (Hermes / Qwen)."""
    calls: list[dict[str, Any]] = []
    for block in re.findall(r"<tool_call>(.*?)(?:</tool_call>|$)", text, re.DOTALL):
        block = block.strip()
        try:
            data = json.loads(block)
        except ValueError:
            m = re.search(r"\{.*\}", block, re.DOTALL)
            try:
                data = json.loads(m.group(0)) if m else None
            except ValueError:
                data = None
        if not isinstance(data, dict) or not data.get("name"):
            continue
        args = data.get("arguments", data.get("parameters", {}))
        calls.append(
            {
                "id": new_call_id(),
                "name": str(data["name"]),
                "arguments": args if isinstance(args, str) else json.dumps(args),
            }
        )
    return calls


def prompt_progress(chunk: dict[str, Any]) -> dict[str, int] | None:
    """llama.cpp (`return_progress`): how many of the prompt's uncached tokens it has read."""
    p = chunk.get("prompt_progress")
    if not isinstance(p, dict):
        return None
    total, processed, cache = p.get("total"), p.get("processed"), p.get("cache") or 0
    if not all(isinstance(v, int) for v in (total, processed, cache)) or total <= cache:
        return None
    return {"processed": min(max(processed - cache, 0), total - cache), "total": total - cache}


class _Turn:
    """Accumulates one streamed completion into events."""

    def __init__(self, text_tools: bool = False) -> None:
        self.splitter = ThinkSplitter()
        # Tool calls written as text are held back from the content and parsed at the end.
        self.tool_splitter = (
            ThinkSplitter("<tool_call>", "</tool_call>", "tool") if text_tools else None
        )
        self.tool_text: list[str] = []  # one entry per <tool_call> block
        self._in_tool_block = False
        self.calls: dict[int, dict[str, Any]] = {}
        self.finish_reason: str | None = None
        self.ended = False  # the server said that this is all
        self.damaged = False  # a part of it couldn't be read
        self.usage: dict[str, Any] | None = None
        self.timings: dict[str, Any] | None = None
        self.started = time.perf_counter()
        self.first_token: float | None = None

    def chunk(self, chunk: dict[str, Any]) -> list[Event]:
        if chunk.get("error"):
            raw = json.dumps(chunk)
            raise context_full_error(raw) or UpstreamError(error_message(raw))
        if isinstance(chunk.get("usage"), dict):
            self.usage = chunk["usage"]
        if isinstance(chunk.get("timings"), dict):
            self.timings = chunk["timings"]
        events: list[Event] = []
        if self.first_token is None and (progress := prompt_progress(chunk)):
            events.append(("prompt_progress", progress))
        for choice in chunk.get("choices") or []:
            delta = choice.get("delta") or choice.get("message") or {}
            reasoning = delta.get("reasoning_content") or delta.get("reasoning")
            if isinstance(reasoning, str) and reasoning:
                self._mark_first()
                events.append(("reasoning_delta", {"text": reasoning}))
            content = delta.get("content")
            if isinstance(content, str) and content:
                self._mark_first()
                events.extend(self._content(self.splitter.feed(content)))
            for i, tc in enumerate(delta.get("tool_calls") or []):
                self._mark_first()
                self._tool_delta(i, tc)
            if choice.get("finish_reason"):
                self.finish_reason = choice["finish_reason"]
        return events

    def _content(self, pieces: list[tuple[str, str]], final: bool = False) -> list[Event]:
        events: list[Event] = []
        if self.tool_splitter is None:
            return [(f"{kind}_delta", {"text": text}) for kind, text in pieces]
        for kind, text in pieces:
            if kind == "content":
                self._tool_pieces(self.tool_splitter.feed(text), events)
            else:
                events.append((f"{kind}_delta", {"text": text}))
        if final:
            self._tool_pieces(self.tool_splitter.flush(), events)
        return events

    def _tool_pieces(self, parts: list[tuple[str, str]], events: list[Event]) -> None:
        for kind, text in parts:
            if kind == "tool":
                if not self._in_tool_block:
                    self.tool_text.append("")
                    self._in_tool_block = True
                self.tool_text[-1] += text
            else:
                self._in_tool_block = False
                events.append(("content_delta", {"text": text}))
        if self.tool_splitter is not None and not self.tool_splitter.in_think:
            self._in_tool_block = False

    def _tool_delta(self, position: int, tc: dict[str, Any]) -> None:
        index = tc.get("index")
        if not isinstance(index, int):
            # Whole calls in one chunk (or a non-streamed message): no index.
            index = (
                len(self.calls) if tc.get("id") or tc.get("function", {}).get("name") else position
            )
        call = self.calls.setdefault(index, {"id": None, "name": "", "arguments": ""})
        if tc.get("id"):
            call["id"] = tc["id"]
        fn = tc.get("function") or {}
        if fn.get("name"):
            call["name"] += fn["name"] if not call["name"].endswith(fn["name"]) else ""
        args = fn.get("arguments")
        if isinstance(args, dict):
            call["arguments"] = json.dumps(args)
        elif isinstance(args, str):
            call["arguments"] += args

    def tool_calls(self) -> list[dict[str, Any]]:
        calls = [
            {"id": c["id"] or new_call_id(), "name": c["name"], "arguments": c["arguments"]}
            for _, c in sorted(self.calls.items())
            if c["name"]
        ]
        if not calls and self.tool_text:
            calls = parse_text_tool_calls(
                "".join(f"<tool_call>{t}</tool_call>" for t in self.tool_text)
            )
        return calls

    def finish(self) -> list[Event]:
        events: list[Event] = self._content(self.splitter.flush(), final=True)
        calls = self.tool_calls()
        if calls:
            events.append(("tool_calls", {"calls": calls}))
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


BROKEN_OFF = (
    "The connection to the model server ended in the middle of the reply. It may have crashed or "
    "run out of memory; check its log, then regenerate."
)
DAMAGED = (
    "The model server sent a tool call that couldn't be read whole, so nothing of it was run. "
    "Try again."
)


def duration(seconds: float) -> str:
    """600 → "10 minutes", 90 → "90 seconds"."""
    if seconds >= 120 and seconds % 60 == 0:
        return f"{int(seconds // 60)} minutes"
    return f"{seconds:g} seconds"


def timeout_message(first: bool, seconds: float) -> str:
    if first:
        return (
            f"The model server sent nothing for {duration(seconds)}. It may still be loading the "
            "model or reading a long prompt: try again, or allow more time in "
            "Settings > Chat defaults."
        )
    return (
        f"The model server stopped sending for {duration(seconds)} in the middle of the reply. "
        "It may have hung or run out of memory; check its log, then regenerate."
    )


def streaming_body(body: dict[str, Any]) -> dict[str, Any]:
    """The request `stream_chat` sends for `body`."""
    return {**body, "stream": True, "stream_options": {"include_usage": True}}


async def stream_chat(
    client: httpx.AsyncClient,
    ep: Endpoint,
    body: dict[str, Any],
    *,
    text_tools: bool = False,
    first_token_timeout: float = FIRST_TOKEN_TIMEOUT,
    idle_timeout: float = IDLE_TIMEOUT,
) -> AsyncIterator[Event]:
    """POST a streaming completion and yield `(event, data)` pairs. Raises UpstreamError.

    Tool calls come as one `tool_calls` event, complete, just before `usage` and `done`.
    `text_tools` also reads calls the model wrote as `<tool_call>` text.
    The reply fails if no token arrives within `first_token_timeout` seconds of the request
    (or of the last `prompt_progress`, from servers that report it), or if the server then
    sends nothing for `idle_timeout` seconds.
    """
    body = streaming_body(body)
    url = f"{api_base(ep.base_url)}/chat/completions"
    turn = _Turn(text_tools)
    loop = asyncio.get_running_loop()
    first_deadline = loop.time() + first_token_timeout

    def time_left() -> float:
        if turn.first_token is None:
            return max(first_deadline - loop.time(), 0.0)
        return idle_timeout

    async def within(aw: Any) -> Any:
        # No `yield` happens inside the timeout, so it can only cancel the read itself.
        try:
            return await asyncio.wait_for(aw, time_left())
        except TimeoutError:
            first = turn.first_token is None
            raise UpstreamError(
                timeout_message(first, first_token_timeout if first else idle_timeout)
            ) from None

    try:
        # httpx's read timeout covers the wait for the response headers; after them, each read
        # gets the time left (`within`).
        timeout = httpx.Timeout(CONNECT_TIMEOUT, read=max(first_token_timeout, idle_timeout))
        async with client.stream(
            "POST", url, json=body, headers=auth_headers(ep), timeout=timeout
        ) as r:
            if r.status_code >= 400:
                text = (await within(r.aread())).decode(errors="replace")
                full = context_full_error(text)
                if full is not None:
                    raise full
                raise UpstreamError(f"HTTP {r.status_code}: {error_message(text)}")
            if r.headers.get("content-type", "").startswith("application/json"):
                # The server ignored `stream: true` and sent the whole completion at once.
                for ev in turn.chunk(json.loads(await within(r.aread()))):
                    yield ev
                turn.ended = True
            else:
                lines = r.aiter_lines()
                while True:
                    try:
                        line = await within(anext(lines))
                    except StopAsyncIteration:
                        break
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        turn.ended = True
                        break
                    try:
                        chunk = json.loads(data)
                    except ValueError:
                        # Half a chunk, unless it's a word some servers send to keep alive.
                        turn.damaged = turn.damaged or data.startswith("{")
                        continue
                    if not isinstance(chunk, dict):
                        continue
                    for ev in turn.chunk(chunk):
                        if ev[0] == "prompt_progress":
                            # It is reading the prompt, not stuck.
                            first_deadline = loop.time() + first_token_timeout
                        yield ev
    except httpx.ReadTimeout as exc:
        first = turn.first_token is None
        raise UpstreamError(
            timeout_message(first, first_token_timeout if first else idle_timeout)
        ) from exc
    except (httpx.HTTPError, httpx.InvalidURL) as exc:
        raise UpstreamError(describe_error(exc)) from exc
    # Some servers leave out the end mark, others the finish reason. One of them has to be there.
    whole = turn.ended or turn.finish_reason is not None
    problem = "" if whole else BROKEN_OFF
    if whole and turn.damaged and turn.tool_calls():
        problem = DAMAGED
    for ev in turn.finish():
        if problem and ev[0] in ("tool_calls", "done"):
            continue
        yield ev
    if problem:
        raise UpstreamError(problem)


async def complete(
    client: httpx.AsyncClient, ep: Endpoint, body: dict[str, Any], seconds: float = 30.0
) -> str:
    """One non-streamed completion; returns the reply text with any `<think>` part removed."""
    return (await complete_or_cut(client, ep, body, seconds))[0]


async def complete_or_cut(
    client: httpx.AsyncClient, ep: Endpoint, body: dict[str, Any], seconds: float = 30.0
) -> tuple[str, bool]:
    """`complete`, and whether the text was cut off at `max_tokens`."""
    url = f"{api_base(ep.base_url)}/chat/completions"
    try:
        r = await client.post(
            url, json={**body, "stream": False}, headers=auth_headers(ep), timeout=seconds
        )
    except (httpx.HTTPError, httpx.InvalidURL) as exc:
        raise UpstreamError(describe_error(exc)) from exc
    if r.status_code >= 400:
        raise context_full_error(r.text) or UpstreamError(
            f"HTTP {r.status_code}: {error_message(r.text)}"
        )
    try:
        choice = r.json()["choices"][0]
        content = choice["message"].get("content") or ""
        cut = choice.get("finish_reason") == "length"
    except (ValueError, KeyError, IndexError, TypeError, AttributeError) as exc:
        raise UpstreamError("Unexpected completion response") from exc
    splitter = ThinkSplitter()
    parts = splitter.feed(str(content)) + splitter.flush()
    return "".join(t for kind, t in parts if kind == "content"), cut
