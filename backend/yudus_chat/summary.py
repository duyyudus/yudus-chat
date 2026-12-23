"""Summaries for "Continue in a new chat": a long chat condensed into a first message.

The model writes the summary in one non-streamed request. What it reads is a plain transcript
of the active branch: user messages and final replies, without tool results, reasoning or file
contents, so it fits where the chat itself no longer does. If even that is too long, turns from
the middle are left out (the start says what the chat is for; the end is where it stands).
"""

from __future__ import annotations

import logging
import re
from typing import Any

import httpx

from .chat_store import Message
from .endpoint_store import Endpoint
from .llm.client import ContextFullError, UpstreamError, complete

log = logging.getLogger("yudus_chat.summary")

SUMMARY_SYSTEM = (
    "You summarise conversations so they can be continued in a new chat that has no access to "
    "the original. Write the summary only: no preamble, no closing remarks."
)
SUMMARY_PROMPT = (
    "Summarise the conversation below. Keep the user's goal and context; facts, figures and "
    "names that were established; decisions and the reasons for them; code, commands or "
    "wording that was settled on (verbatim when short); and open questions or next steps. "
    "Parts marked as left out were there in the original; don't treat them as missing. "
    "Leave out greetings, dead ends and anything superseded. Write in the language of the "
    "conversation, in Markdown, in at most 500 words.\n\n<conversation>\n{transcript}\n"
    "</conversation>"
)
MAX_SUMMARY_TOKENS = 1500
# For the second try, when a model that can't stop thinking spent the first one's tokens on it.
THINKING_TOKENS = 8000
DEFAULT_CONTEXT = 32_768  # when the model's context size isn't known
CHARS_PER_TOKEN = 3  # cautious: most text is nearer 4
TURN_LIMIT = 6_000  # characters kept from any one message


def attachment_names(content: Any) -> list[str]:
    if not isinstance(content, list):
        return []
    return [
        str(p.get("name") or "file")
        for p in content
        if isinstance(p, dict) and p.get("type") in ("attachment", "image_url")
    ]


def shorten(text: str, limit: int) -> str:
    """Cut `text` to `limit` characters from the middle: with a long paste, what the user asks
    is usually above or below it."""
    if len(text) <= limit:
        return text
    note = f"\n[… {len(text) - limit} characters of this message left out …]\n"
    room = max(limit - len(note), 0)
    tail = room // 2
    return text[: room - tail].rstrip() + note + text[len(text) - tail :].lstrip()


def transcript_turns(history: list[Message]) -> list[str]:
    """The active branch as `User: …` / `Assistant: …` turns. Failed replies are left out,
    unless their tools did something."""
    turns: list[str] = []
    for m in history:
        failed = m.role == "assistant" and (m.stats or {}).get("status") == "error"
        if failed and not m.tool_calls:
            continue
        if m.role not in ("user", "assistant"):
            continue
        text = m.text().strip()
        if m.role == "assistant" and m.tool_calls:
            # Earlier rounds' text (before tool calls) is part of what the reply said.
            said = [str(r.get("content") or "").strip() for r in m.tool_calls]
            text = "\n\n".join(t for t in [*said, text] if t)
        names = attachment_names(m.content)
        if names:
            text = f"[Attached: {', '.join(names)}]\n{text}".strip()
        if not text:
            continue
        text = shorten(text, TURN_LIMIT)
        turns.append(f"{'User' if m.role == 'user' else 'Assistant'}: {text}")
    return turns


def fit_transcript(turns: list[str], budget: int) -> str:
    """Join the turns, leaving out turns from the middle until it fits in `budget` characters.

    The first turn always stays (it usually says what the chat is about), then as many of the
    latest turns as fit.
    """
    joined = "\n\n".join(turns)
    if len(joined) <= budget or len(turns) <= 1:
        return shorten(joined, budget)
    first, rest = turns[0], turns[1:]
    kept: list[str] = []
    used = len(first) + 80  # room for the "left out" note
    for t in reversed(rest):
        if used + len(t) + 2 > budget:
            break
        kept.insert(0, t)
        used += len(t) + 2
    dropped = len(rest) - len(kept)
    note = f"[… {dropped} message{'s' if dropped != 1 else ''} left out to fit …]"
    return "\n\n".join([shorten(first, max(budget - 80, 0)), note, *kept])


def budget_for(context_len: int | None, reply: int = MAX_SUMMARY_TOKENS) -> int:
    """Characters of transcript that fit with the instructions and the summary itself."""
    ctx = context_len or DEFAULT_CONTEXT
    room = ctx - reply - 600  # summary + system prompt + instructions
    return max(room, 500) * CHARS_PER_TOKEN


def smaller_budget(budget: int, exc: ContextFullError) -> int:
    """The next try's budget after the server said the request didn't fit.

    When the server gives both sizes (llama.cpp does), scale by how far over it was, with room
    for the summary; else halve.
    """
    if exc.prompt_tokens and exc.n_ctx and exc.prompt_tokens > 0:
        room = max(exc.n_ctx - MAX_SUMMARY_TOKENS - 600, 200)
        return min(int(budget * room / exc.prompt_tokens * 0.9), budget * 9 // 10)
    return budget // 2


def clean_summary(raw: str) -> str:
    text = raw.strip()
    text = re.sub(r"^(?:#+\s*)?summary\s*:?\s*\n", "", text, flags=re.IGNORECASE)
    return text.strip()


async def complete_without_thinking(
    http: httpx.AsyncClient, ep: Endpoint, body: dict[str, Any], seconds: float
) -> str:
    """`complete` with thinking switched off; sent again without the switch if it's refused."""
    body = {**body, "chat_template_kwargs": {"enable_thinking": False}}
    try:
        return await complete(http, ep, body, seconds)
    except ContextFullError:
        raise
    except UpstreamError as exc:
        if not str(exc).startswith(("HTTP 400", "HTTP 422")):
            raise
        body.pop("chat_template_kwargs")
        return await complete(http, ep, body, seconds)


async def summarize(
    http: httpx.AsyncClient,
    ep: Endpoint,
    model: str,
    history: list[Message],
    *,
    context_len: int | None = None,
    seconds: float = 600.0,
) -> str:
    """The summary text. Raises UpstreamError (ContextFullError if nothing fits)."""
    return await write_summary(
        http, ep, model, transcript_turns(history), context_len=context_len, seconds=seconds
    )


async def write_summary(
    http: httpx.AsyncClient,
    ep: Endpoint,
    model: str,
    turns: list[str],
    *,
    system: str = SUMMARY_SYSTEM,
    prompt: str = SUMMARY_PROMPT,
    context_len: int | None = None,
    seconds: float = 600.0,
    tokens: int = MAX_SUMMARY_TOKENS,
) -> str:
    """Ask the model to sum up a transcript, shortened to what fits, in at most `tokens`. Raises
    UpstreamError."""
    if not turns:
        raise UpstreamError("There's nothing to summarise yet.")
    budget = budget_for(context_len, tokens)
    max_tokens = tokens
    for _ in range(5):
        body = {
            "model": model,
            "messages": [
                {"role": "system", "content": system},
                {
                    "role": "user",
                    "content": prompt.format(transcript=fit_transcript(turns, budget)),
                },
            ],
            "max_tokens": max_tokens,
            "temperature": 0.3,
        }
        try:
            text = clean_summary(await complete_without_thinking(http, ep, body, seconds))
        except ContextFullError as exc:
            budget = smaller_budget(budget, exc)
            log.info("summary didn't fit; trying %s characters", budget)
            continue
        if not text and max_tokens == tokens:
            max_tokens = max(
                tokens + 1, min(THINKING_TOKENS, (context_len or DEFAULT_CONTEXT) // 3)
            )
            budget = min(budget, budget_for(context_len, max_tokens))
            continue
        if not text:
            raise UpstreamError("The model wrote an empty summary. Try again.")
        return text
    raise ContextFullError("Even a shortened transcript doesn't fit in the model's context.")
