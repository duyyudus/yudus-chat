"""The model ↔ tools loop for one reply.

A reply is one assistant message, however many tool rounds it takes. Each round that ends in
tool calls is kept in `message.tool_calls` as `{content, reasoning, think_ms, calls}`; the last
round's text is the message's own content and reasoning. When the conversation goes back to the
model, each kept round becomes an `assistant` message with `tool_calls` followed by one `tool`
message per call, as the OpenAI API expects.

Events, beyond the plain streaming ones:
    tool_call    {round, call_id, name, arguments, think_ms}  # first call of a round closes it
    tool_progress {call_id, meta}  # what a long call (a helper) has done so far
    tool_status  {call_id, status: "running" | "needs_approval", started_at?, arguments?, meta?}
                 # started_at in ms, when running; arguments and meta (the tool's preview,
                 # such as a diff) with needs_approval
    tool_result  {call_id, ok, status, summary, meta, duration_ms, cached}

Tools that ask first (run_python, MCP tools by default) pause their call with
`tool_status: needs_approval` until `POST /chats/{id}/tool-approval` answers it (`Approvals`).
Other calls of the same round keep running meanwhile.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

import httpx

from .context_fit import ContextFit, tools_chars
from .endpoint_store import Endpoint
from .llm.client import ContextFullError, UpstreamError, stream_chat
from .tools.registry import ArgumentError, CallRunner, Tool, ToolContext, parse_arguments

DEFAULT_MAX_ROUNDS = 8

Emit = Callable[[str, dict[str, Any]], Awaitable[None]]


@dataclass(slots=True)
class Round:
    content: str = ""
    reasoning: str = ""
    think_ms: int | None = None
    calls: list[dict[str, Any]] = field(default_factory=list)

    def to_json(self) -> dict[str, Any]:
        return {
            "content": self.content,
            "reasoning": self.reasoning or None,
            "think_ms": self.think_ms,
            "calls": self.calls,
        }


class ReplyState:
    """What one reply has produced so far. Saved as it stands, even if the reply is cut short."""

    def __init__(self) -> None:
        self.rounds: list[Round] = []
        self.content: list[str] = []
        self.reasoning: list[str] = []
        self.think_started: float | None = None
        self.think_ms: int | None = None
        self.completion_tokens = 0
        self.usage: dict[str, Any] = {}
        # Tool results this reply left out to fit the context (context_fit.py).
        self.context_trimmed = 0

    def add(self, event: str, text: str) -> None:
        if event == "reasoning_delta":
            if self.think_started is None:
                self.think_started = time.perf_counter()
            self.reasoning.append(text)
        else:
            self.end_thinking()
            self.content.append(text)

    def end_thinking(self) -> None:
        if self.think_started is not None and self.think_ms is None:
            self.think_ms = round((time.perf_counter() - self.think_started) * 1000)

    def add_usage(self, data: dict[str, Any]) -> dict[str, Any]:
        """Totals across rounds: tokens written add up; the prompt size is the latest.

        `context_tokens` is how much of the context the conversation fills after this round:
        the round's prompt plus what it wrote.
        """
        if isinstance(data.get("completion_tokens"), int):
            self.completion_tokens += data["completion_tokens"]
            self.usage["completion_tokens"] = self.completion_tokens
        for k in ("prompt_tokens", "tok_per_s"):
            if data.get(k) is not None:
                self.usage[k] = data[k]
        if isinstance(data.get("prompt_tokens"), int):
            self.usage["context_tokens"] = data["prompt_tokens"] + (
                data.get("completion_tokens") or 0
            )
        return {
            "prompt_tokens": self.usage.get("prompt_tokens"),
            "completion_tokens": self.usage.get("completion_tokens"),
            "tok_per_s": self.usage.get("tok_per_s"),
            "context_tokens": self.usage.get("context_tokens"),
        }

    def close_round(self) -> Round:
        """Move the text written so far into a new round (it ended in tool calls)."""
        self.end_thinking()
        r = Round("".join(self.content), "".join(self.reasoning), self.think_ms)
        self.rounds.append(r)
        self.content, self.reasoning = [], []
        self.think_started = self.think_ms = None
        return r

    def finish_calls(self) -> None:
        cancel_calls([r.to_json() for r in self.rounds])


def cancel_calls(rounds: list[dict[str, Any]]) -> None:
    """Calls still running or waiting for approval when the reply ended (stopped or failed)."""
    for r in rounds:
        for c in r.get("calls") or []:
            if c.get("status") in ("running", "needs_approval"):
                c.update(status="cancelled", ok=False, summary="Cancelled")
                c.pop("started_at", None)


class Approvals:
    """Tool calls waiting for the user's Run / Skip, for one reply.

    `allowed` holds tools the chat runs without asking; "Always allow in this chat" adds to it
    and also answers this reply's other waiting calls of the same tool. Neither holds for calls
    that always ask (changes to private files).
    """

    def __init__(self, allowed: list[str] | None = None) -> None:
        self.allowed: set[str] = set(allowed or [])
        self._pending: dict[str, tuple[str, asyncio.Future[bool | str], bool]] = {}

    def is_allowed(self, tool_name: str) -> bool:
        return tool_name in self.allowed

    def pending(self) -> list[str]:
        return list(self._pending)

    def tool_of(self, call_id: str) -> str | None:
        entry = self._pending.get(call_id)
        return entry[0] if entry else None

    def always_asks(self, call_id: str) -> bool:
        entry = self._pending.get(call_id)
        return entry is not None and entry[2]

    async def wait(self, call_id: str, tool_name: str, always_asks: bool = False) -> bool | str:
        """True to run the call, False to skip it; the answer, for a question."""
        fut: asyncio.Future[bool | str] = asyncio.get_running_loop().create_future()
        self._pending[call_id] = (tool_name, fut, always_asks)
        try:
            return await fut
        finally:
            self._pending.pop(call_id, None)

    def answer(
        self, call_id: str, approve: bool, always: bool = False, text: str | None = None
    ) -> bool:
        """Resolve a waiting call. False if no such call is waiting. `text`: the answer to a
        question."""
        entry = self._pending.get(call_id)
        if entry is None:
            return False
        name, fut, always_asks = entry
        if not fut.done():
            fut.set_result(text if approve and text is not None else approve)
        if approve and always and not always_asks:
            self.allowed.add(name)
            for other, (n, f, asks) in list(self._pending.items()):
                if n == name and not asks and not f.done():
                    f.set_result(True)
                    self._pending.pop(other, None)
        return True


# --- conversation sent back to the model -----------------------------------------------


UNFINISHED_RESULT = (
    "[No result: the reply was stopped, or is still being written. This call may not have run, "
    "or only partly.]"
)


def limit_message(rounds: int) -> dict[str, Any]:
    """Tells the model why it can't call tools now. Without it, it goes on calling them: some
    servers fail the reply then, others drop the calls and the reply ends in the middle."""
    text = (
        f"[From the app: this reply has used all its {rounds} tool rounds, so tools are off now. "
        "Don't call any. Answer with what you have; if the task isn't finished, say what is "
        "done and what is left, so the user can ask you to go on.]"
    )
    return {"role": "user", "content": text}


def _args_json(arguments: Any) -> str:
    return arguments if isinstance(arguments, str) else json.dumps(arguments, ensure_ascii=False)


def round_messages(
    rounds: list[dict[str, Any]], *, reasoning: bool = False
) -> list[dict[str, Any]]:
    """Kept rounds as `assistant(tool_calls)` + `tool` messages.

    A call without a result (the reply was stopped or failed) gets a note as its result: the
    round's other calls may have changed files, and so may a command that was stopped.

    `reasoning`: send each round's reasoning back as `reasoning_content`. Thinking models
    (Qwen3 and others) expect it for tool rounds of the reply in progress.
    """
    out: list[dict[str, Any]] = []
    for r in rounds:
        calls = r.get("calls") or []
        if not calls:
            continue
        msg: dict[str, Any] = {
            "role": "assistant",
            "content": r.get("content") or "",
            "tool_calls": [
                {
                    "id": c["id"],
                    "type": "function",
                    "function": {"name": c["name"], "arguments": _args_json(c.get("arguments"))},
                }
                for c in calls
            ],
        }
        if reasoning and r.get("reasoning"):
            msg["reasoning_content"] = r["reasoning"]
        out.append(msg)
        out.extend(
            {"role": "tool", "tool_call_id": c["id"], "content": c.get("result", UNFINISHED_RESULT)}
            for c in calls
        )
    return out


def images_message(images: list[tuple[str, list[str]]]) -> dict[str, Any]:
    """A user message showing the model what this round's tools drew, `(call id, data URLs)`.

    Most servers take images only in user messages, so they can't go in the tool results.
    """
    parts: list[dict[str, Any]] = [
        {
            "type": "text",
            "text": "[Rendered output of the tool calls above, for you to check. "
            "The user already sees it; this isn't from the user.]",
        }
    ]
    for _, urls in images:
        parts.extend({"type": "image_url", "image_url": {"url": u}} for u in urls)
    return {"role": "user", "content": parts}


def display_arguments(raw: Any) -> Any:
    try:
        return parse_arguments(raw)
    except ArgumentError:
        return raw


# --- the loop --------------------------------------------------------------------------


def stream_timeouts(timeouts: dict[str, Any] | None) -> dict[str, float]:
    """Settings `timeouts` → `stream_chat` keyword arguments (missing keys keep its defaults)."""
    out: dict[str, float] = {}
    for key, arg in (("first_token", "first_token_timeout"), ("between_tokens", "idle_timeout")):
        value = (timeouts or {}).get(key)
        if isinstance(value, int | float) and not isinstance(value, bool) and value > 0:
            out[arg] = float(value)
    return out


async def run_loop(
    emit: Emit,
    *,
    http: httpx.AsyncClient,
    ep: Endpoint,
    body: dict[str, Any],
    tools: list[Tool],
    ctx: ToolContext,
    state: ReplyState,
    max_rounds: int = DEFAULT_MAX_ROUNDS,
    text_tools: bool = False,
    approvals: Approvals | None = None,
    retry_without: list[str] | None = None,
    timeouts: dict[str, Any] | None = None,
    vision: bool = False,
    progress: Callable[[], Awaitable[None]] | None = None,
    fit: ContextFit | None = None,
) -> str:
    """Stream the reply, running tool calls between rounds. Returns the finish reason.

    After `max_rounds` tool rounds the model is asked to answer without tools.
    `retry_without`: request keys to drop and try once more if the server rejects the request
    (HTTP 400 / 422) before streaming anything: optional switches some servers refuse.
    `timeouts`: `{first_token, between_tokens}` in seconds, for each model request.
    `vision`: the model takes images; tools' `model_images` from the last round go to it.
    `fit`: leaves out old tool results when the conversation gets too long for the context.
    `progress`: called when a round's calls start and when they are done, to save the reply.
    Raises UpstreamError; cancelling stops the stream and any running tool.
    """
    body = dict(body)
    approvals = approvals or Approvals()
    entries: dict[str, dict[str, Any]] = {}
    # The last round's images for the model, by call. Only that round's: older ones cost
    # context and the model has already looked at them.
    seen: list[tuple[str, list[str]]] = []

    async def running(call_id: str) -> None:
        """The call starts now (again, after an approval): the card counts from here."""
        started_at = round(time.time() * 1000)
        if entry := entries.get(call_id):
            entry.update(status="running", started_at=started_at)
        await emit(
            "tool_status", {"call_id": call_id, "status": "running", "started_at": started_at}
        )

    async def approve(
        call_id: str, tool: Tool, args: dict[str, Any], preview: dict[str, Any]
    ) -> bool:
        if approvals.is_allowed(tool.name) and not preview.get("always_asks"):
            return True
        return bool(await wait_for_user(call_id, tool, args, preview))

    async def ask(
        call_id: str, tool: Tool, args: dict[str, Any], preview: dict[str, Any]
    ) -> str | None:
        answer = await wait_for_user(call_id, tool, args, preview)
        return answer if isinstance(answer, str) else None

    async def report(call_id: str, meta: dict[str, Any]) -> None:
        if entry := entries.get(call_id):
            entry["meta"] = meta
        await emit("tool_progress", {"call_id": call_id, "meta": meta})

    async def wait_for_user(
        call_id: str, tool: Tool, args: dict[str, Any], preview: dict[str, Any]
    ) -> bool | str:
        entry = entries.get(call_id)
        if entry is not None:
            # The card shows the arguments as the tool will get them, and what the tool's
            # preview found (a file change's diff) until the result replaces it.
            entry.update(arguments=args, status="needs_approval", meta=preview)
        await emit(
            "tool_status",
            {"call_id": call_id, "status": "needs_approval", "arguments": args, "meta": preview},
        )
        answer = await approvals.wait(call_id, tool.name, bool(preview.get("always_asks")))
        if answer is not False:
            await running(call_id)
        return answer

    runner = CallRunner(tools, ctx, approve, ask, report)
    base_messages = list(body["messages"])
    finish_reason = "stop"
    round_no = 0
    fit = fit or ContextFit()
    specs = [t.spec() for t in tools]
    extra = tools_chars(specs)
    while True:
        last = round_no >= max_rounds
        everything = base_messages + round_messages(
            [r.to_json() for r in state.rounds], reasoning=True
        )
        fit.make_room(everything, extra)
        messages, trimmed = fit.apply(everything)
        # After making room, which keeps the results at the very end.
        if seen and vision and not last:
            messages.append(images_message(seen))
        if last and tools:
            messages.append(limit_message(max_rounds))
        request = {**body, "messages": messages}
        if tools:
            request["tools"] = specs
            if last:
                request["tool_choice"] = "none"
        calls: list[dict[str, Any]] = []
        streamed = False
        fit.sending(request)
        try:
            async for event, data in stream_chat(
                http,
                ep,
                request,
                text_tools=text_tools and bool(tools),
                **stream_timeouts(timeouts),
            ):
                if event == "prompt_progress":
                    await emit(event, data)
                    continue
                if not streamed and trimmed > state.context_trimmed:
                    # The shorter request went through: say what was left out.
                    state.context_trimmed = trimmed
                    await emit("context_trimmed", {"count": trimmed})
                streamed = True
                if event in ("reasoning_delta", "content_delta"):
                    state.add(event, data["text"])
                    await emit(event, data)
                elif event == "tool_calls":
                    calls = data["calls"]
                elif event == "usage":
                    fit.answered(data)
                    await emit("usage", state.add_usage(data))
                elif event == "done":
                    finish_reason = data.get("finish_reason") or "stop"
        except ContextFullError as exc:
            # Each try leaves out more, until there is nothing left to leave out.
            if streamed or not fit.refused(everything, exc, extra):
                raise
            continue
        except UpstreamError as exc:
            droppable = [k for k in retry_without or [] if k in body]
            if streamed or not droppable or not str(exc).startswith(("HTTP 400", "HTTP 422")):
                raise
            for k in droppable:
                body.pop(k)
            retry_without = []
            continue
        if not calls or not tools or last:
            return "stop" if finish_reason == "tool_calls" else finish_reason

        rnd = state.close_round()
        index = len(state.rounds) - 1
        for c in calls:
            entry = {
                "id": c["id"],
                "name": c["name"],
                "arguments": display_arguments(c["arguments"]),
                "status": "running",
            }
            rnd.calls.append(entry)
            entries[c["id"]] = entry
            await emit(
                "tool_call",
                {
                    "round": index,
                    "call_id": c["id"],
                    "name": c["name"],
                    "arguments": entry["arguments"],
                    "think_ms": rnd.think_ms,
                },
            )
        for c in calls:
            await running(c["id"])
        if progress:
            await progress()

        async def one(entry: dict[str, Any], raw: Any) -> None:
            outcome = await runner.run(entry["id"], entry["name"], raw)
            res = outcome.result
            if res.model_images:
                seen.append((entry["id"], res.model_images))
            entry.pop("started_at", None)
            entry.update(
                arguments=outcome.arguments,
                status=outcome.status,
                ok=res.ok,
                summary=res.summary,
                meta=res.meta,
                result=res.text,
                duration_ms=outcome.duration_ms,
                cached=outcome.cached,
            )
            await emit(
                "tool_result",
                {
                    "call_id": entry["id"],
                    "ok": res.ok,
                    "status": outcome.status,
                    "summary": res.summary,
                    "meta": res.meta,
                    "duration_ms": outcome.duration_ms,
                    "cached": outcome.cached,
                },
            )

        seen.clear()
        await asyncio.gather(
            *(one(e, c["arguments"]) for e, c in zip(rnd.calls, calls, strict=True))
        )
        seen.sort(key=lambda x: [e["id"] for e in rnd.calls].index(x[0]))
        round_no += 1
        if progress:
            await progress()
