"""Side chats: a discussion next to a chat, of a passage ("Ask side question") or going on from a
reply ("Side chat", without a quote).

A side chat is a temporary chat with `Chat.side` set, so tools, files, branches and everything
else work as in any chat. The model also reads the chat it is about: that chat's conversation up
to that message comes first, and the side chat's first message gets the passage, if there is one.
Both are put together for each request only; the chat itself never changes, and nothing is stored.

The request begins exactly as the main chat's do: the same tools and system prompt, then the same
messages. A server reuses what it has read of a prompt only up to the first difference, so with
tools of its own a side chat would have it read the whole conversation again. What a side chat
may not do is refused when it is called (`limited`), and said with the passage (`limits`).
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from .chat_store import (
    Attachment,
    MemoryChats,
    Message,
    SideOf,
    SqliteChats,
    attachment_ids,
    path_to,
)
from .helper import git_only
from .summary import shorten
from .tools import run_command
from .tools.registry import Tool, ToolContext, ToolResult

QUOTE_LIMIT = 8_000  # characters; the whole message is in the conversation anyway

SIDE_PROMPT = (
    "I have a side question about this passage of our conversation:\n\n"
    "<passage>\n{quote}\n</passage>\n\n"
    "Answer the question itself, briefly. Don't carry on with the main conversation.\n\n"
)

# Without a passage. Says nothing of a reply: it may be one the model isn't shown.
FOLLOW_PROMPT = (
    "This is a side chat: it goes on from this point of our main conversation, which doesn't see "
    "it.\n\n"
)


async def _refuse(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    return ToolResult(
        "Error: this can't be done in a side chat. Answer without it, or tell the user to ask "
        "for it in the main chat.",
        summary="Not in a side chat",
        ok=False,
    )


def refuses(t: Tool) -> bool:
    """The browser is the main chat's, and so is the folder: here it is only for reading."""
    return t.group == "Browser" or (t.changes and t.needs_folder)


def limited(tools: list[Tool], settings: dict[str, Any]) -> list[Tool]:
    """The main chat's tools as a side chat may use them. The model is told the same of each."""
    git = run_command.settings_of(settings)["git_unasked"]
    return [
        replace(
            t,
            run=git_only if t.name == "run_command" and git else _refuse,
            preview=None,
            unasked=None,
            always_ask=None,
            needs_approval=False,
            told_asks=t.needs_approval,
            changes=False,
            reports=False,
        )
        if refuses(t)
        else t
        for t in tools
    ]


def limits(tools: list[Tool], settings: dict[str, Any], in_folder: bool, own: bool = False) -> str:
    """What the model is told a side chat can't do with the main chat's `tools`; "" if nothing.
    `own`: the folder is the main chat's own workspace, where attached files are in ../uploads."""
    names = {t.name for t in tools}
    refused = [t for t in tools if refuses(t)]
    parts = []
    if any(t.group != "Browser" and t.name != "run_command" for t in refused):
        parts.append("Files in the folder can be read but not changed.")
    if any(t.group == "Browser" for t in refused):
        parts.append("The browser can't be used.")
    if "run_command" in names:
        git = run_command.settings_of(settings)["git_unasked"]
        parts.append(
            "Of commands, only plain git status, diff, log, show and branch can be run."
            if git
            else "Commands can't be run."
        )
    if "run_python" in names and in_folder:
        parts.append(
            "run_python starts in an empty temporary folder instead of the chat's, with attached "
            f"files in uploads/{' (not ../uploads/)' if own else ''}."
        )
    if not parts:
        return ""
    return "In a side chat some tools are limited. " + " ".join(parts) + "\n\n"


def _parts(content: Any) -> list[Any]:
    return content if isinstance(content, list) else [{"type": "text", "text": str(content or "")}]


def _says_nothing(m: Message) -> bool:
    """A reply with nothing in it, or that failed before any tool ran: the model isn't shown it."""
    if m.role != "assistant":
        return False
    failed = (m.stats or {}).get("status") == "error"
    return not m.tool_calls and (failed or not m.text().strip())


def join_history(
    before: list[Message], quote: str, history: list[Message], limits: str = ""
) -> list[Message]:
    """The chat up to the message, then the side chat, its first message with any passage."""
    if not history:
        return before
    before = list(before)
    while before and _says_nothing(before[-1]):
        before.pop()
    first = history[0]
    about = SIDE_PROMPT.format(quote=shorten(quote, QUOTE_LIMIT)) if quote else FOLLOW_PROMPT
    said = about + limits
    intro = {"type": "text", "text": said}
    content = [intro, *_parts(first.content)]
    if before and before[-1].role == "user":
        # Some chat templates refuse two user messages in a row: put both in one.
        # It keeps the main chat's id, by which a notice belongs to it (folder_context.py).
        first = before.pop()
        content = [*_parts(first.content), *content]
    return [*before, replace(first, content=content), *history[1:]]


async def context(
    store: SqliteChats | MemoryChats, side: SideOf, history: list[Message], limits: str = ""
) -> tuple[list[Message], dict[str, Attachment]]:
    """What the model reads for a side chat, and the main chat's files it refers to. `store` is
    where the main chat is."""
    before = path_to(await store.messages(side.chat_id), side.message_id)
    ids = [i for m in before for i in attachment_ids(m.content)]
    files = {a.id: a for a in await store.attachments(side.chat_id, ids, True)} if ids else {}
    return join_history(before, side.quote, history, limits), files
