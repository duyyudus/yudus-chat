"""The model ↔ tools loop for one reply.

A reply is one assistant message, however many tool rounds it takes. Each round that ends in
tool calls is kept in `message.tool_calls` as `{content, reasoning, think_ms, calls}`; the last
round's text is the message's own content and reasoning. When the conversation goes back to the
model, each kept round becomes an `assistant` message with `tool_calls` followed by one `tool`
message per call, as the OpenAI API expects.

Events, beyond the plain streaming ones:
    tool_call    {round, call_id, name, arguments, think_ms}  # first call of a round closes it
    tool_progress {call_id, meta}  # what a long call (a helper) has done so far
    tool_status  {call_id, status: "queued" | "running" | "needs_approval", started_at?,
                 arguments?, meta?}
                 # started_at in ms, when running; arguments and meta (the tool's preview,
                 # such as a diff) with needs_approval
    tool_result  {call_id, ok, status, summary, meta, duration_ms, cached, arguments?}
    compacting   {}  # the conversation's older part is being summarised, to fit the context…
    compacted    {summary, before, after}  # …and this stands for it now (null: it didn't work out)

`call_id` is unique in the reply. Models may reuse ids or give none, so what they gave is kept
apart (`provider_id`) and only used in requests.

Each step of a call that can change something is saved as it happens: before it starts, and once
it is done. So after a crash the chat knows which changes were made, which never began, and which
are uncertain (`cancel_calls`).

Tools that ask first (run_python, MCP tools by default) pause their call with
`tool_status: needs_approval` until `POST /chats/{id}/tool-approval` answers it (`Approvals`).
Other calls of the same round keep running meanwhile.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import secrets
import time
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import dataclass, field
from typing import Any

import httpx

from .compact import with_summary
from .context_fit import WORTH_SUMMARY, ContextFit, message_chars, tools_chars
from .endpoint_store import Endpoint
from .image_metadata import clean_url
from .lifecycle import Phase, Run
from .llm.client import ContextFullError, UpstreamError, new_call_id, stream_chat, streaming_body
from .settle import finished
from .tools.registry import (
    ASK_USER,
    AUTO,
    ArgumentError,
    CallOutcome,
    CallRunner,
    Tool,
    ToolContext,
    ToolResult,
    deciding,
    parse_arguments,
    take_decision,
)

DEFAULT_MAX_ROUNDS = 8
# Limits no useful reply reaches, for a model that runs wild.
MAX_ROUND_CALLS = 50
MAX_CALLS = 1000
# The same call failing the same way: after this many times the model is told so…
SAME_FAILURES = 3
# …and after this many rounds in a row with nothing but such repeats, it has to answer.
STUCK_ROUNDS = 4
# When older rounds of a reply are summarised, this many of the latest stay as they are.
KEEP_ROUNDS = 2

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
        # What stands for the conversation before this reply's message and for this many of its
        # rounds (compact.py). All of it is still kept with the chat.
        self.summary: str | None = None
        self.compacted = 0
        # About how many tokens the request had before and after that.
        self.compacted_sizes: dict[str, int] = {}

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

    def add_usage(
        self, data: dict[str, Any], parts: dict[str, int] | None = None
    ) -> dict[str, Any]:
        """Totals across rounds: tokens written add up; the prompt size is the latest.

        `context_tokens` is how much of the context the conversation fills after this round:
        the round's prompt plus what it wrote. `parts` is about what that consists of
        (ContextFit.breakdown).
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
            self.usage["context_parts"] = parts
        return {
            "prompt_tokens": self.usage.get("prompt_tokens"),
            "completion_tokens": self.usage.get("completion_tokens"),
            "tok_per_s": self.usage.get("tok_per_s"),
            "context_tokens": self.usage.get("context_tokens"),
            "context_parts": self.usage.get("context_parts"),
        }

    def close_round(self) -> Round:
        """Move the text written so far into a new round (it ended in tool calls)."""
        self.end_thinking()
        r = Round("".join(self.content), "".join(self.reasoning), self.think_ms)
        self.rounds.append(r)
        self.content, self.reasoning = [], []
        self.think_started = self.think_ms = None
        return r

    def finish_calls(self) -> list[dict[str, Any]]:
        return cancel_calls([r.to_json() for r in self.rounds])


def is_uncertain(call: dict[str, Any]) -> bool:
    """Whether a call may have changed something, but it isn't known what."""
    status = call.get("status")
    return status == "unknown" or (status == "running" and bool(call.get("changes")))


def cancel_calls(rounds: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Settle the calls that had no result when the reply ended (stopped, failed, or the app was
    closed), and return them. One that was changing something is `unknown`: it may have done all,
    some or none of it. The others are `cancelled`."""
    out = []
    for r in rounds:
        for c in r.get("calls") or []:
            if c.get("status") not in ("queued", "running", "needs_approval"):
                continue
            if is_uncertain(c):
                c.update(status="unknown", ok=False, summary="Interrupted")
            else:
                never_ran = c["status"] != "running"
                c.update(status="cancelled", ok=False, summary="Cancelled", never_ran=never_ran)
            c.pop("started_at", None)
            out.append(c)
    return out


class Asked:
    """One question to the user about a call."""

    def __init__(self, tool: str, always_asks: bool) -> None:
        self.id = secrets.token_hex(8)
        # What "Always allow" has to name: another one once the tool was set to ask again.
        self.always_id = self.id
        self.tool = tool
        self.always_asks = always_asks
        self.held = False  # an answer is being saved
        self.answer: asyncio.Future[bool | str] = asyncio.get_running_loop().create_future()


class Approvals:
    """Tool calls waiting for the user's Run / Skip, for one reply.

    `allowed` holds tools the chat runs without asking, and as `auto:<name>` those where the model
    decides which calls ask; "Always allow in this chat" adds to it
    and also answers this reply's other waiting calls of the same tool. Neither holds for calls
    that always ask (changes to private files).
    """

    def __init__(self, allowed: list[str] | None = None) -> None:
        self.allowed: set[str] = set(allowed or [])
        self._pending: dict[str, Asked] = {}

    def is_allowed(self, tool_name: str) -> bool:
        return tool_name in self.allowed

    def is_auto(self, tool_name: str) -> bool:
        return AUTO + tool_name in self.allowed

    def pending(self) -> list[str]:
        return list(self._pending)

    def tool_of(self, call_id: str) -> str | None:
        asked = self._pending.get(call_id)
        return asked.tool if asked else None

    def id_of(self, call_id: str) -> str | None:
        """Which question about the call is open. A call can be asked about again, when what it
        would do has changed; an answer holds only for the question it was given to."""
        asked = self._pending.get(call_id)
        return asked.id if asked else None

    def always_id_of(self, call_id: str) -> str | None:
        asked = self._pending.get(call_id)
        return asked.always_id if asked else None

    def questions(self) -> list[dict[str, str]]:
        """The questions that can be answered now. What isn't among them never can be again."""
        return [
            {"id": a.id, "always_id": a.always_id}
            for a in self._pending.values()
            if not a.answer.done()
        ]

    def ask_again(self, tools: Callable[[str], bool]) -> list[dict[str, str]]:
        """The user wants these tools to ask: an "Always allow" from before that, which may still
        be on its way, doesn't count any more. Returns the waiting calls' `tool_status`."""
        out = []
        for call_id, asked in self._pending.items():
            if asked.always_asks or not tools(asked.tool):
                continue
            asked.always_id = secrets.token_hex(8)
            out.append(
                {
                    "call_id": call_id,
                    "status": "needs_approval",
                    "approval_id": asked.id,
                    "always_id": asked.always_id,
                }
            )
        return out

    def always_asks(self, call_id: str) -> bool:
        asked = self._pending.get(call_id)
        return asked is not None and asked.always_asks

    def is_held(self, call_id: str) -> bool:
        asked = self._pending.get(call_id)
        return asked is not None and asked.held

    @contextlib.contextmanager
    def hold(self, call_id: str) -> Iterator[None]:
        """Keep other answers away from a waiting call while this one is saved."""
        asked = self._pending[call_id]
        asked.held = True
        try:
            yield
        finally:
            asked.held = False

    def open(self, call_id: str, tool_name: str, always_asks: bool = False) -> Asked:
        """Have a question that can be answered from now on."""
        asked = self._pending[call_id] = Asked(tool_name, always_asks)
        return asked

    async def wait(
        self, call_id: str, tool_name: str, always_asks: bool = False, asked: Asked | None = None
    ) -> bool | str:
        """True to run the call, False to skip it; the answer, for a question."""
        asked = asked or self.open(call_id, tool_name, always_asks)
        try:
            return await asked.answer
        finally:
            if self._pending.get(call_id) is asked:
                del self._pending[call_id]

    def answer(
        self, call_id: str, approve: bool, always: bool = False, text: str | None = None
    ) -> bool:
        """Resolve a waiting call, once. False if no such call is waiting. `text`: the answer to a
        question."""
        asked = self._pending.pop(call_id, None)
        if asked is None or asked.answer.done():
            return False
        asked.answer.set_result(text if approve and text is not None else approve)
        if approve and always and not asked.always_asks:
            self.allowed.add(asked.tool)
            for other, a in list(self._pending.items()):
                if a.tool == asked.tool and not a.always_asks and not a.answer.done():
                    a.answer.set_result(True)
                    del self._pending[other]
        return True


# --- conversation sent back to the model -----------------------------------------------


UNFINISHED_RESULT = (
    "[No result: the reply was stopped, or is still being written. This call may not have run, "
    "or only partly.]"
)


NEVER_RAN_RESULT = "[This call never ran: the reply ended before it started.]"
UNCERTAIN_RESULT = (
    "[No result: this call was interrupted while it ran, or is still running. It may have done "
    "all, some or none of its work. Check what is there now before you do any of it again.]"
)


def _missing_result(call: dict[str, Any]) -> str:
    if is_uncertain(call):
        return UNCERTAIN_RESULT
    if call.get("never_ran") or call.get("status") in ("queued", "needs_approval"):
        return NEVER_RAN_RESULT
    return UNFINISHED_RESULT


def limit_message(rounds: int, why: str = "") -> dict[str, Any]:
    """Tells the model why it can't call tools now. Without it, it goes on calling them: some
    servers fail the reply then, others drop the calls and the reply ends in the middle."""
    why = why or f"this reply has used all its {rounds} tool rounds"
    text = (
        f"[From the app: {why}, so tools are off now. "
        "Don't call any. Answer with what you have; if the task isn't finished, say what is "
        "done and what is left, so the user can ask you to go on.]"
    )
    return {"role": "user", "content": text}


def _args_json(arguments: Any) -> str:
    return arguments if isinstance(arguments, str) else json.dumps(arguments, ensure_ascii=False)


def _request_ids(calls: list[dict[str, Any]]) -> list[str]:
    """The ids a round's calls have in requests: the model's own, unless it used one twice."""
    given = [c.get("provider_id") or c["id"] for c in calls]
    return [g if given.count(g) == 1 else c["id"] for g, c in zip(given, calls, strict=True)]


def _as_said(call: dict[str, Any]) -> Any:
    """A call's arguments with what the model decided about asking. Without it, it would see calls
    that lack a required argument, and may leave it out itself."""
    args = call.get("arguments")
    if ASK_USER in call and isinstance(args, dict):
        return {**args, ASK_USER: call[ASK_USER]}
    return args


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
        ids = _request_ids(calls)
        msg: dict[str, Any] = {
            "role": "assistant",
            "content": r.get("content") or "",
            "tool_calls": [
                {
                    "id": i,
                    "type": "function",
                    "function": {"name": c["name"], "arguments": _args_json(_as_said(c))},
                }
                for i, c in zip(ids, calls, strict=True)
            ],
        }
        if reasoning and r.get("reasoning"):
            msg["reasoning_content"] = r["reasoning"]
        out.append(msg)
        out.extend(
            {
                "role": "tool",
                "tool_call_id": i,
                "content": c["result"] if "result" in c else _missing_result(c),
            }
            for i, c in zip(ids, calls, strict=True)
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
            "The chat shows it to the user too; this isn't from the user.]",
        }
    ]
    for _, urls in images:
        parts.extend({"type": "image_url", "image_url": {"url": clean_url(u)}} for u in urls)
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


class Repeats:
    """Notices a model that makes the same failing call over and over."""

    def __init__(self) -> None:
        self._failed: dict[str, int] = {}
        self.rounds = 0  # in a row, with nothing but repeated failures

    def seen(self, outcome: CallOutcome) -> bool:
        """Count a finished call. True if it failed as it did before; the result then says so."""
        res = outcome.result
        if res.ok:
            return False
        key = json.dumps([outcome.name, outcome.arguments, res.text], sort_keys=True, default=str)
        n = self._failed[key] = self._failed.get(key, 0) + 1
        if n >= SAME_FAILURES:
            res.text += (
                f"\n\n[From the app: this call has now failed {n} times in the same way. Making it "
                "again won't help: do something else, or tell the user what is in the way.]"
            )
        return n > 1

    def round_done(self, repeats: list[bool]) -> None:
        self.rounds = self.rounds + 1 if repeats and all(repeats) else 0


def _refusal(n: int, call: dict[str, Any], cut_off: bool, left: int) -> str:
    """Why a call isn't run at all ("" if it is). `n`: its place in the round. `left`: how many
    more this reply may make."""
    if n >= MAX_ROUND_CALLS:
        return (
            f"too many calls at once: only the first {MAX_ROUND_CALLS} were run. Make this one "
            "again if you still need it."
        )
    if n >= left:
        return f"this reply has reached its limit of {MAX_CALLS} tool calls, so this was not run."
    if cut_off and isinstance(call["arguments"], str):
        # Mended (registry.parse_arguments), it would run with half of what the model meant,
        # such as writing half a file.
        try:
            json.loads(call["arguments"] or "{}")
        except ValueError:
            return (
                "the reply reached its token limit in the middle of this call, so it was not run. "
                "Do it in smaller steps, such as writing a file in parts."
            )
    return ""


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
    compact: Callable[[list[dict[str, Any]], int], Awaitable[str | None]] | None = None,
    run: Run | None = None,
    sending: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
) -> str:
    """Stream the reply, running tool calls between rounds. Returns the finish reason.

    After `max_rounds` tool rounds the model is asked to answer without tools.
    `retry_without`: request keys to drop and try once more if the server rejects the request
    (HTTP 400 / 422) before streaming anything: optional switches some servers refuse.
    `timeouts`: `{first_token, between_tokens}` in seconds, for each model request.
    `vision`: the model takes images; tools' `model_images` from the last round go to it.
    `fit`: leaves out old tool results when the conversation gets too long for the context.
    `progress`: called to save the reply: when a round's calls start and when they are done, and
    around each call that changes something.
    `compact`: summarises the messages it gets, when leaving out results isn't enough. The number
    says how many of this reply's oldest open rounds are among them. None if it can't.
    `run`: is told the phase the reply is in and what happens (lifecycle.py).
    `sending`: gets each request just before it is sent.
    Raises UpstreamError; cancelling stops the stream and any running tool, and returns only when
    nothing runs any more.
    """
    body = dict(body)
    run = run or Run()
    approvals = approvals or Approvals()
    entries: dict[str, dict[str, Any]] = {}
    # The last round's images for the model, by call. Only that round's: older ones cost
    # context and the model has already looked at them.
    seen: list[tuple[str, list[str]]] = []

    async def running(call_id: str, args: dict[str, Any]) -> None:
        """The call starts now: the card counts from here."""
        started_at = round(time.time() * 1000)
        if entry := entries.get(call_id):
            entry.update(status="running", started_at=started_at, arguments=args)
            if entry.get("changes") and progress:
                await progress()
        await emit(
            "tool_status", {"call_id": call_id, "status": "running", "started_at": started_at}
        )

    async def approve(
        call_id: str, tool: Tool, args: dict[str, Any], preview: dict[str, Any]
    ) -> bool | str:
        # A call for another tool's work (a helper's report) has no say of its own: that one asks.
        own = call_id in entries and entries[call_id]["name"] == tool.name
        sure = own and call_id in runner.sure and approvals.is_auto(tool.name)
        if (sure or approvals.is_allowed(tool.name)) and not preview.get("always_asks"):
            return True
        return await wait_for_user(call_id, tool, args, preview)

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
        asks = bool(preview.get("always_asks"))
        asked = approvals.open(call_id, tool.name, asks)
        if entry is not None:
            # The card shows the arguments as the tool will get them, and what the tool's
            # preview found (a file change's diff) until the result replaces it.
            entry.update(arguments=args, status="needs_approval", meta=preview)
        await emit(
            "tool_status",
            {
                "call_id": call_id,
                "status": "needs_approval",
                "approval_id": asked.id,
                "arguments": args,
                "meta": preview,
            },
        )
        run.move(Phase.WAITING)
        run.record("asked", call=call_id, tool=tool.name)
        answer = await approvals.wait(call_id, tool.name, asks, asked)
        if not approvals.pending():
            run.move(Phase.EXECUTING)
        run.record("answered", call=call_id, yes=answer is not False)
        if answer is not False:
            if entry is not None:
                entry["status"] = "queued"
            await emit("tool_status", {"call_id": call_id, "status": "queued"})
        return answer

    async def squeeze(messages: list[dict[str, Any]], refused: bool = False) -> bool:
        """Put a summary in place of the older part of `messages`, all of the conversation. False
        if that isn't possible or doesn't make it shorter. `refused`: the server didn't take it as
        it is, so any gain is worth a try."""
        nonlocal base_messages, squeezed_at
        open_rounds = len(state.rounds) - state.compacted
        cut = max(open_rounds - KEEP_ROUNDS, 0)
        head = 1 if base_messages[0].get("role") == "system" else 0
        at = len(base_messages) - 1  # the message being answered, which stays as it is
        # The notes are on it too only if they are on what was done about it.
        end = at + (1 if cut else 0)
        end += sum(1 + len(r.calls) for r in state.rounds[state.compacted : state.compacted + cut])
        # Once per round: if it didn't help, it won't the next time either.
        if compact is None or squeezed_at == len(state.rounds) or end <= head:
            return False
        older = fit.apply(messages)[0][head:end]
        gain = sum(message_chars(m) for i, m in enumerate(older, head) if i != at)
        size = (fit.context_len or 0) * fit.chars_per_token
        if not refused and gain < WORTH_SUMMARY * size:
            return False
        squeezed_at = len(state.rounds)
        await emit("compacting", {})
        started = time.perf_counter()
        before = fit.tokens(messages, extra)
        summary = await compact(older, cut)
        ms = round((time.perf_counter() - started) * 1000)
        after = 0
        if summary is not None:
            shorter = [*base_messages[:head], with_summary(summary, asked)]
            rest = [r.to_json() for r in state.rounds[state.compacted + cut :]]
            gone = sum(1 for m in messages[head:end] if m.get("role") == "tool")
            after = fit.tokens(shorter + round_messages(rest, reasoning=True), extra, gone)
        ok = summary is not None and after < before
        run.record("compacted", ok=ok, rounds=cut, ms=ms, before=before, after=after)
        if not ok:
            await emit("compacted", {"summary": None})
            return False
        state.summary = summary
        state.compacted += cut
        state.compacted_sizes = {"before": before, "after": after}
        base_messages = shorter
        fit.dropped(gone)
        if progress:
            await progress()
        await emit("compacted", {"summary": summary, **state.compacted_sizes})
        return True

    # As the chat is now: what is set to Auto during the reply asks until the next one.
    decides = {
        t.name
        for t in tools
        if approvals.is_auto(t.name) and (t.needs_approval if t.told_asks is None else t.told_asks)
    }
    runner = CallRunner(tools, ctx, approve, ask, report, running, decides)
    base_messages = list(body["messages"])
    asked = base_messages[-1]
    squeezed_at = -1
    repeats = Repeats()
    made = 0  # calls let through, also those then skipped, answered from before or not valid
    finish_reason = "stop"
    round_no = 0
    fit = fit or ContextFit()
    specs = [deciding(t.spec()) if t.name in decides else t.spec() for t in tools]
    extra = tools_chars(specs)
    while True:
        run.move(Phase.GENERATING)
        why_off = ""
        if repeats.rounds >= STUCK_ROUNDS:
            why_off = "the same calls keep failing in the same way"
        elif made >= MAX_CALLS:
            why_off = f"this reply has tried {made} tool calls, which is the limit"
        last = round_no >= max_rounds or bool(why_off)
        everything = base_messages + round_messages(
            [r.to_json() for r in state.rounds[state.compacted :]], reasoning=True
        )
        fit.make_room(everything, extra)
        if fit.is_full(everything, extra) and await squeeze(everything):
            continue
        messages, trimmed = fit.apply(everything)
        conversation = len(messages)
        # After making room, which keeps the results at the very end.
        if seen and vision and not last:
            messages.append(images_message(seen))
        if last and tools:
            messages.append(limit_message(max_rounds, why_off))
        request = {**body, "messages": messages}
        if tools:
            request["tools"] = specs
            if last:
                request["tool_choice"] = "none"
        calls: list[dict[str, Any]] = []
        streamed = False
        fit.sending(request, len(messages) - conversation)
        if sending:
            await sending(streaming_body(request))
        sent = time.perf_counter()
        run.record("request", round=len(state.rounds), messages=len(messages), left_out=trimmed)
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
                    await emit("usage", state.add_usage(data, fit.breakdown(data)))
                elif event == "done":
                    finish_reason = data.get("finish_reason") or "stop"
        except ContextFullError as exc:
            # Each try leaves out more, until there is nothing left to leave out.
            run.record("context_full", tokens=exc.prompt_tokens, limit=exc.n_ctx)
            if streamed:
                raise
            if fit.refused(everything, exc, extra) or await squeeze(everything, refused=True):
                continue
            raise
        except UpstreamError as exc:
            droppable = [k for k in retry_without or [] if k in body]
            if streamed or not droppable or not str(exc).startswith(("HTTP 400", "HTTP 422")):
                raise
            for k in droppable:
                body.pop(k)
            retry_without = []
            continue
        run.record(
            "answer",
            finish=finish_reason,
            calls=len(calls),
            ms=round((time.perf_counter() - sent) * 1000),
        )
        if not calls or not tools or last:
            return "stop" if finish_reason == "tool_calls" else finish_reason

        rnd = state.close_round()
        index = len(state.rounds) - 1
        run.move(Phase.EXECUTING)
        for c in calls:
            # Ids are often numbered per answer ("call_0"), so they come again in a later round.
            call_id = c["id"] if c["id"] not in entries else new_call_id()
            entry = {
                "id": call_id,
                "name": c["name"],
                "arguments": display_arguments(c["arguments"]),
                "status": "queued",
            }
            if call_id != c["id"]:
                entry["provider_id"] = c["id"]
            if tool := runner.tools.get(c["name"]):
                if isinstance(entry["arguments"], dict):
                    said = entry["arguments"]
                    entry["arguments"], sure = take_decision(tool, said)
                    if tool.name in decides and entry["arguments"] is not said:
                        entry[ASK_USER] = not sure  # for the model, which sees its calls again
                if tool.changes:
                    entry["changes"] = True
            rnd.calls.append(entry)
            entries[call_id] = entry
            await emit(
                "tool_call",
                {
                    "round": index,
                    "call_id": call_id,
                    "name": c["name"],
                    "arguments": entry["arguments"],
                    "think_ms": rnd.think_ms,
                },
            )
        if progress:
            await progress()

        async def one(entry: dict[str, Any], raw: Any, refusal: str) -> bool:
            shown = entry["arguments"]  # as `tool_call` had them
            if refusal:
                res = ToolResult(f"Error: {refusal}", summary="Not run", ok=False)
                outcome = CallOutcome(entry["id"], entry["name"], entry["arguments"], res, 0)
            else:
                try:
                    outcome = await runner.run(entry["id"], entry["name"], raw)
                except asyncio.CancelledError:
                    tool = runner.tools.get(entry["name"])
                    if tool and tool.all_or_nothing:
                        entry["status"] = "queued"  # as good as never started
                    raise
            repeated = repeats.seen(outcome)
            res = outcome.result
            if res.model_images:
                seen.append((entry["id"], res.model_images))
                if vision and res.meta.get("images"):
                    # The chat waits with them until the model has looked.
                    res.meta["checked"] = True
            entry.pop("started_at", None)
            if outcome.confirmed:
                entry["confirmed"] = True
            if outcome.settled:
                entry["settled"] = True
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
            run.record(
                "tool",
                call=entry["id"],
                tool=entry["name"],
                status=outcome.status,
                ms=outcome.duration_ms,
                cached=outcome.cached or None,
            )
            if entry.get("changes") and progress:
                await progress()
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
                    # Mended (names, types), so the card shows what is kept, not what came.
                    **({"arguments": outcome.arguments} if outcome.arguments != shown else {}),
                },
            )
            return repeated

        seen.clear()
        cut_off = finish_reason == "length"
        refusals = [_refusal(n, c, cut_off, MAX_CALLS - made) for n, c in enumerate(calls)]
        made += refusals.count("")
        tasks = [
            asyncio.create_task(one(e, c["arguments"], why))
            for e, c, why in zip(rnd.calls, calls, refusals, strict=True)
        ]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_EXCEPTION)
        finally:
            # Stopped, or the app itself failed in one: none may go on without the reply.
            for t in tasks:
                t.cancel()
            await finished(tasks)
        for t in tasks:
            if not t.cancelled() and (failed := t.exception()):
                raise failed
        repeats.round_done([t.result() for t in tasks])
        seen.sort(key=lambda x: [e["id"] for e in rnd.calls].index(x[0]))
        round_no += 1
        if progress:
            await progress()
