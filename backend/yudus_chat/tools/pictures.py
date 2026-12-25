"""Pictures a tool shows in the chat, and the model drawing one again.

A model that sees images checks its pictures and often makes a better version at once. Each
picture has a number (`meta.images[].number`), unique in the conversation, and a call can say
which ones it makes again (`replaces`). The chat then shows only the new version, with the old
one inside its tool card. Without `replaces` nothing is hidden: it may be another picture.
"""

from __future__ import annotations

import re
from typing import Any

from .registry import ToolContext

REPLACES: dict[str, Any] = {
    "type": "array",
    "items": {"type": "integer"},
    "description": "Numbers of pictures from this reply that this makes again, e.g. to fix a "
    "flaw: the user then sees only the new version. Leave out for a different picture.",
}
REPLACES_ALIASES = {"replace": "replaces", "redraws": "replaces", "revises": "replaces"}


def add_pictures(args: dict[str, Any], ctx: ToolContext, images: list[Any], ok: bool) -> list[int]:
    """Number the images, and return those they take the place of. A call that failed takes the
    place of none: what it made may be only a part."""
    # Loose models give 3, "3", "[3]" or "picture 3".
    given = {int(n) for n in re.findall(r"\d+", str(args.get("replaces") or ""))}
    old = sorted(given & ctx.pictures) if images and ok else []
    for image in images:
        image["number"] = ctx.next_picture
        ctx.pictures.add(ctx.next_picture)
        ctx.next_picture += 1
    return old


def how_to_replace(images: list[Any]) -> str:
    """Tells the model how to make these again."""
    numbers = [i["number"] for i in images]
    return (
        f"set `replaces` to {numbers}, so the user sees only the new version"
        if len(numbers) == 1
        else f"set `replaces` to the numbers of those it makes again (of {numbers}), so the user "
        "sees only the new versions"
    )
