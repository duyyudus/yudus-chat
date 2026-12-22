"""Keeping a conversation inside the model's context by leaving out its oldest tool results.

Tool results (files read, pages fetched, command output) are the usual bulk of a long chat. When
a request would fill most of the context, the oldest ones are replaced by a short note, enough of
them at once that it doesn't happen again soon: each time, the server has to read the changed
prompt again. What was left out stays out: the conversation's tool results are numbered in order,
and each reply saves how many from the start are left out by then. A branch builds on its own
replies, so it has its own number.

The user's messages, the model's text and its calls stay. So do loaded skills, which are
instructions, and the results the model is answering now.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from .llm.client import ContextFullError

TRIMMED_RESULT = (
    "[This result was left out to make room in the context, so you can't see it now. Don't quote "
    "or restate details of it from memory: call the tool again for what you need from it.]"
)
MIN_RESULT = 2 * len(TRIMMED_RESULT)  # shorter ones aren't worth it
KEEP_TOOLS = {"skill"}

START = 0.8  # share of the context at which results are left out…
TARGET = 0.6  # …until it is down to this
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


def _droppable(messages: list[dict[str, Any]]) -> list[tuple[int, bool]]:
    """Every tool result's place in `messages`, and whether it may be left out."""
    out: list[tuple[int, bool]] = []
    names: list[str] = []
    for i, m in enumerate(messages):
        if m.get("role") != "tool":
            calls = m.get("tool_calls") or []
            names = [(c.get("function") or {}).get("name") or "" for c in calls]
            continue
        # Results follow their calls in the same order (agent_loop.round_messages).
        name = names.pop(0) if names else ""
        content = m.get("content")
        long = isinstance(content, str) and len(content) > MIN_RESULT
        out.append((i, long and name not in KEEP_TOOLS))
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
        self._sent = 0  # characters in the last request

    def apply(self, messages: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], int]:
        """The messages without what is left out, and how many results this reply added to it."""
        out = list(messages)
        new = 0
        for n, (i, ok) in enumerate(_droppable(messages)[: self.left_out]):
            if ok:
                out[i] = {**messages[i], "content": TRIMMED_RESULT}
                new += n >= self._before
        return out, new

    def _leave_out(self, messages: list[dict[str, Any]], chars: float, least: float = 0) -> bool:
        """Leave out further results, oldest first, until `chars` are saved. False if there is
        nothing to leave out, or it saves less than `least`."""
        end = len(messages)  # the results at the very end are the ones being answered
        while end > 0 and messages[end - 1].get("role") == "tool":
            end -= 1
        saved, upto = 0, self.left_out
        for n, (i, ok) in enumerate(_droppable(messages)):
            if saved >= chars or i >= end:
                break
            if n >= self.left_out and ok:
                saved += len(messages[i]["content"]) - len(TRIMMED_RESULT)
                upto = n + 1
        if not saved or saved < least:
            return False
        self.left_out = upto
        if self.on_change:
            self.on_change(upto)
        return True

    def _size(self, messages: list[dict[str, Any]], extra: int) -> int:
        return extra + sum(message_chars(m) for m in self.apply(messages)[0])

    def make_room(self, messages: list[dict[str, Any]], extra: int = 0) -> None:
        """Before a request: leave results out if it would fill most of the context. `extra`:
        characters that go with the messages (the tools' descriptions)."""
        if not self.context_len:
            return
        size, room = self._size(messages, extra), self.context_len * self.chars_per_token
        if size > START * room:
            self._leave_out(messages, size - TARGET * room, WORTH * room)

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

    def sending(self, request: dict[str, Any]) -> None:
        self._sent = sum(message_chars(m) for m in request["messages"]) + tools_chars(
            request.get("tools")
        )

    def answered(self, usage: dict[str, Any]) -> None:
        if isinstance(usage.get("prompt_tokens"), int):
            self._learn(usage["prompt_tokens"])

    def _learn(self, tokens: int) -> None:
        """How many characters a token has in this chat: code and other languages differ a lot."""
        ratio = self._sent / tokens if tokens > 0 else 0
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
        n, r = s.get("left_out"), s.get("chars_per_token")
        if isinstance(n, int) and not isinstance(n, bool):
            left_out = max(left_out, n)
        if isinstance(r, int | float) and 0.3 <= r <= 6:
            ratio = float(r)
    return left_out, ratio
