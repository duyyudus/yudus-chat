"""Keeping a conversation inside the model's context by leaving out its oldest tool results.

Tool results (files read, pages fetched, command output) are the usual bulk of a long chat. When
a request would fill most of the context, the oldest ones are replaced by a short note, enough of
them at once that it doesn't happen again soon: each time, the server has to read the changed
prompt again. What was left out stays out: the conversation's tool results are numbered in order,
and each reply saves how many from the start are left out by then. A branch builds on its own
replies, so it has its own number.

With the result of a `write_file` or `edit_file` goes the text its call wrote or replaced: the
file has it, and in a long coding job these texts are the bulk.

The user's messages, the model's text and its other calls stay. So do loaded skills, the
user's answers, helpers' reports and the results the model is answering now.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from .compact import INTRO, OUTRO
from .llm.client import ContextFullError
from .tools.registry import LEFT_OUT_TEXT

TRIMMED_RESULT = (
    "[This result was left out to make room in the context, so you can't see it now. Don't quote "
    "or restate details of it from memory: call the tool again for what you need from it.]"
)
MIN_RESULT = 2 * len(TRIMMED_RESULT)  # shorter ones aren't worth it
# Instructions, the user's answers, and reports that took a helper long to write.
KEEP_TOOLS = {"skill", "question", "task"}
# Tools whose long arguments are a file's text, so they can be read there.
FILE_TEXT_TOOLS = {
    "write_file",
    "edit_file",
    "write_workbook",
    "edit_workbook",
    "format_workbook",
    "write_document",
}
# A widget's page is nowhere else, but the user still has it on screen.
LEFT_OUT_PAGE = (
    "[This page was left out to make room in the context. The user still sees it. To change it, "
    "write the whole page again. This note is not a page: never give it.]"
)
MIN_TEXT = 2 * len(LEFT_OUT_TEXT)

START = 0.8  # share of the context at which results are left out…
TARGET = 0.6  # …until it is down to this
FULL = 0.9  # if it is still above this, the older part is summarised (compact.py)
WORTH_SUMMARY = 0.1  # …unless that is less than this: notes on it would take as much
WORTH = 0.05  # not for less than this: the server would read the prompt again for nothing

CHARS_PER_TOKEN = 3.5  # until the server has said how many tokens a request had
IMAGE_CHARS = 3_000  # an image's data says nothing about its tokens


def message_chars(m: dict[str, Any]) -> int:
    content = m.get("content")
    n = len(m.get("reasoning_content") or "")
    if isinstance(content, str):
        n += len(content)
    for p in content if isinstance(content, list) else []:
        n += len(p.get("text") or "") if p.get("type") == "text" else IMAGE_CHARS
    for c in m.get("tool_calls") or []:
        f = c.get("function") or {}
        n += len(f.get("name") or "") + len(f.get("arguments") or "")
    return n


def _summary_chars(m: dict[str, Any]) -> int:
    """How much of a user message is the summary in front of it (compact.with_summary)."""
    content = m.get("content")
    texts = [content] if isinstance(content, str) else [p.get("text") for p in content or []]
    for text in texts:
        start = (text or "").find(INTRO)
        end = text.find(OUTRO, start) if start >= 0 else -1
        if end >= 0:
            return end + len(OUTRO) - start
    return 0


def request_parts(request: dict[str, Any], from_app: int = 0) -> dict[str, int]:
    """What a request consists of, in characters. `from_app`: how many messages at its end the
    app added for the tools (pictures they drew, that they are off now)."""
    parts = dict.fromkeys(("system", "tools", "messages", "summary", "replies", "tool_calls"), 0)
    parts["tools"] = tools_chars(request.get("tools"))
    messages = request["messages"]
    for i, m in enumerate(messages):
        n, role = message_chars(m), m.get("role")
        if role == "system":
            parts["system"] += n
        elif role == "tool" or i >= len(messages) - from_app:
            parts["tool_calls"] += n
        elif role == "assistant":
            calls = message_chars({"tool_calls": m.get("tool_calls")})
            parts["tool_calls"] += calls
            parts["replies"] += n - calls
        else:
            summary = _summary_chars(m)
            parts["summary"] += summary
            parts["messages"] += n - summary
    return parts


def _is_long(v: Any) -> bool:
    if isinstance(v, list | dict):  # a workbook's rows
        v = json.dumps(v, ensure_ascii=False)
    return isinstance(v, str) and len(v) > MIN_TEXT


def _short_arguments(name: str, arguments: str) -> str | None:
    """A file or widget call's arguments without the long texts, or None if there is nothing to
    leave out."""
    if name not in FILE_TEXT_TOOLS | {"widget"} or len(arguments) <= MIN_TEXT:
        return None
    try:
        args = json.loads(arguments)
    except ValueError:
        return None
    if not isinstance(args, dict):
        return None
    # Not by name: the model may have used another one (registry.normalize_arguments).
    note = LEFT_OUT_PAGE if name == "widget" else LEFT_OUT_TEXT
    short = {k: note if _is_long(v) else v for k, v in args.items()}
    return json.dumps(short, ensure_ascii=False) if short != args else None


@dataclass
class _Trim:
    """What leaving out one tool result does."""

    at: int  # the result's place in the messages
    result: bool  # its text is replaced
    call: tuple[int, int] | None = None  # its call: the message's place, and which call in it
    arguments: str | None = None  # what the call's arguments become, if they change
    saved: int = 0  # characters


def _trims(messages: list[dict[str, Any]]) -> list[_Trim]:
    """One for every tool result, in order; those with nothing `saved` stay as they are."""
    out: list[_Trim] = []
    calls: list[tuple[int, int, dict[str, Any]]] = []
    for i, m in enumerate(messages):
        if m.get("role") != "tool":
            calls = [
                (i, k, c.get("function") or {}) for k, c in enumerate(m.get("tool_calls") or [])
            ]
            continue
        # Results follow their calls in the same order (agent_loop.round_messages).
        at, k, function = calls.pop(0) if calls else (-1, 0, {})
        name = function.get("name") or ""
        content = m.get("content")
        trim = _Trim(i, result=False)
        if isinstance(content, str) and len(content) > MIN_RESULT and name not in KEEP_TOOLS:
            trim.result = True
            trim.saved = len(content) - len(TRIMMED_RESULT)
        arguments = function.get("arguments") or ""
        short = _short_arguments(name, arguments)
        if short is not None:
            trim.call, trim.arguments = (at, k), short
            trim.saved += len(arguments) - len(short)
        out.append(trim)
    return out


class ContextFit:
    """Decides what one reply's requests leave out. `left_out` is how many of the conversation's
    tool results, from its start, are replaced (those that may be)."""

    def __init__(
        self,
        context_len: int | None = None,
        left_out: int = 0,
        chars_per_token: float | None = None,
        on_change: Callable[[int], None] | None = None,
    ) -> None:
        self.context_len = context_len
        self.left_out = self._before = left_out
        self.chars_per_token = chars_per_token or CHARS_PER_TOKEN
        self.on_change = on_change
        self._sent: dict[str, int] = {}  # characters in the last request (request_parts)

    def apply(
        self, messages: list[dict[str, Any]], gone: int = 0
    ) -> tuple[list[dict[str, Any]], int]:
        """The messages without what is left out, and how many results this reply added to it.
        `gone`: this many of the conversation's first results aren't among them (`dropped`)."""
        out = list(messages)
        new = 0
        for n, t in enumerate(_trims(messages)[: max(self.left_out - gone, 0)]):
            if t.result:
                out[t.at] = {**messages[t.at], "content": TRIMMED_RESULT}
            if t.call:
                at, k = t.call
                calls = list(out[at]["tool_calls"])
                calls[k] = {
                    **calls[k],
                    "function": {**calls[k]["function"], "arguments": t.arguments},
                }
                out[at] = {**out[at], "tool_calls": calls}
            new += n >= self._before - gone and bool(t.saved)
        return out, new

    def _leave_out(self, messages: list[dict[str, Any]], chars: float, least: float = 0) -> bool:
        """Leave out further results, oldest first, until `chars` are saved. False if there is
        nothing to leave out, or it saves less than `least`."""
        end = len(messages)  # the results at the very end are the ones being answered
        while end > 0 and messages[end - 1].get("role") == "tool":
            end -= 1
        saved, upto = 0, self.left_out
        for n, t in enumerate(_trims(messages)):
            if saved >= chars or t.at >= end:
                break
            if n >= self.left_out and t.saved:
                saved += t.saved
                upto = n + 1
        if not saved or saved < least:
            return False
        self.left_out = upto
        if self.on_change:
            self.on_change(upto)
        return True

    def _size(self, messages: list[dict[str, Any]], extra: int, gone: int = 0) -> int:
        return extra + sum(message_chars(m) for m in self.apply(messages, gone)[0])

    def tokens(self, messages: list[dict[str, Any]], extra: int = 0, gone: int = 0) -> int:
        """About how many tokens a request with these messages has. `gone`: see `apply`."""
        return round(self._size(messages, extra, gone) / self.chars_per_token)

    def make_room(self, messages: list[dict[str, Any]], extra: int = 0) -> None:
        """Before a request: leave results out if it would fill most of the context. `extra`:
        characters that go with the messages (the tools' descriptions)."""
        if not self.context_len:
            return
        size, room = self._size(messages, extra), self.context_len * self.chars_per_token
        if size > START * room:
            self._leave_out(messages, size - TARGET * room, WORTH * room)

    def is_full(self, messages: list[dict[str, Any]], extra: int = 0) -> bool:
        """Whether a request still fills the context after `make_room`."""
        if not self.context_len:
            return False
        return self._size(messages, extra) > FULL * self.context_len * self.chars_per_token

    def dropped(self, results: int) -> None:
        """The conversation's first `results` tool results are no longer among the messages (a
        summary stands for them), so the others count from there."""
        self.left_out = max(self.left_out - results, 0)
        self._before = max(self._before - results, 0)
        if self.on_change:
            self.on_change(self.left_out)

    def refused(
        self, messages: list[dict[str, Any]], exc: ContextFullError, extra: int = 0
    ) -> bool:
        """The server said the request doesn't fit. True if it is worth trying again."""
        if exc.prompt_tokens:
            self._learn(exc.prompt_tokens)
        self.context_len = exc.n_ctx or self.context_len
        size = self._size(messages, extra)
        room = size
        if self.context_len:
            room = min(size, int(self.context_len * self.chars_per_token))
        return self._leave_out(messages, size - TARGET * room)

    def sending(self, request: dict[str, Any], from_app: int = 0) -> None:
        self._sent = request_parts(request, from_app)

    def breakdown(self, usage: dict[str, Any]) -> dict[str, int] | None:
        """About how many tokens each part of the context takes after an answer. The server only
        counts the whole prompt, so that is shared out by characters; what the model just wrote
        goes to its replies. Adds up to the prompt and the answer."""
        prompt, chars = usage.get("prompt_tokens"), sum(self._sent.values())
        if not isinstance(prompt, int) or not chars:
            return None
        parts = {k: round(prompt * n / chars) for k, n in self._sent.items()}
        parts[max(parts, key=lambda k: parts[k])] += prompt - sum(parts.values())
        parts["replies"] += usage.get("completion_tokens") or 0
        return {k: n for k, n in parts.items() if n > 0}

    def answered(self, usage: dict[str, Any]) -> None:
        if isinstance(usage.get("prompt_tokens"), int):
            self._learn(usage["prompt_tokens"])

    def _learn(self, tokens: int) -> None:
        """How many characters a token has in this chat: code and other languages differ a lot."""
        ratio = sum(self._sent.values()) / tokens if tokens > 0 else 0
        # Ollama cuts a long prompt and counts what is left, which would look like huge tokens.
        if 0.3 <= ratio <= 6:
            self.chars_per_token = ratio

    def stats(self) -> dict[str, Any]:
        """What the next reply needs, saved with this one."""
        return {
            **({"left_out": self.left_out} if self.left_out else {}),
            "chars_per_token": round(self.chars_per_token, 2),
        }


def tools_chars(specs: list[dict[str, Any]] | None) -> int:
    return len(json.dumps(specs, ensure_ascii=False)) if specs else 0


def from_stats(history_stats: list[dict[str, Any]]) -> tuple[int, float | None]:
    """`left_out` and `chars_per_token` from the stats of a branch's replies, in order."""
    left_out, ratio = 0, None
    for s in history_stats:
        if s.get("compaction"):
            left_out = 0  # results count from the summary on
        n, r = s.get("left_out"), s.get("chars_per_token")
        if isinstance(n, int) and not isinstance(n, bool):
            left_out = max(left_out, n)
        if isinstance(r, int | float) and 0.3 <= r <= 6:
            ratio = float(r)
    return left_out, ratio
