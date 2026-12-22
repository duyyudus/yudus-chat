"""Side chats ("Ask side question"): a discussion of a passage, next to the chat it is from.

A side chat is a temporary chat with `Chat.side` set, so tools, files, branches and everything
else work as in any chat. The model also reads the chat it is about: that chat's conversation up
to the passage's message comes first, and the side chat's first message gets the passage. Both
are put together for each request only; the chat itself never changes, and nothing is stored.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from .chat_store import Attachment, Chats, Message, SideOf, attachment_ids, path_to
from .summary import shorten

QUOTE_LIMIT = 8_000  # characters; the whole message is in the conversation anyway

SIDE_PROMPT = (
    "I have a side question about this passage of our conversation:\n\n"
    "<passage>\n{quote}\n</passage>\n\n"
    "Answer the question itself, briefly. Don't carry on with the main conversation.\n\n"
)


def _parts(content: Any) -> list[Any]:
    return content if isinstance(content, list) else [{"type": "text", "text": str(content or "")}]


def _says_nothing(m: Message) -> bool:
    """A reply with nothing in it, or that failed before any tool ran: the model isn't shown it."""
    if m.role != "assistant":
        return False
    failed = (m.stats or {}).get("status") == "error"
    return not m.tool_calls and (failed or not m.text().strip())


def join_history(before: list[Message], quote: str, history: list[Message]) -> list[Message]:
    """The chat up to the passage, then the side chat, its first message with the passage."""
    if not history:
        return before
    before = list(before)
    while before and _says_nothing(before[-1]):
        before.pop()
    first = history[0]
    intro = {"type": "text", "text": SIDE_PROMPT.format(quote=shorten(quote, QUOTE_LIMIT))}
    content = [intro, *_parts(first.content)]
    if before and before[-1].role == "user":
        # Some chat templates refuse two user messages in a row: put both in one.
        content = [*_parts(before.pop().content), *content]
    return [*before, replace(first, content=content), *history[1:]]


async def context(
    chats: Chats, side: SideOf, history: list[Message]
) -> tuple[list[Message], dict[str, Attachment]] | None:
    """What the model reads for a side chat, and the main chat's files it refers to.

    None when the main chat is gone.
    """
    found = await chats.find(side.chat_id)
    if found is None:
        return None
    store, _ = found
    before = path_to(await store.messages(side.chat_id), side.message_id)
    ids = [i for m in before for i in attachment_ids(m.content)]
    files = {a.id: a for a in await store.attachments(side.chat_id, ids, True)} if ids else {}
    return join_history(before, side.quote, history), files
